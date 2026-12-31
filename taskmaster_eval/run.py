"""Schedule, execute and preserve the evidence for recruiter intake trials."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter
from uuid import uuid4

from pydantic_ai import Agent, UsageLimits, capture_run_messages
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from sie_runner import SIEError
from skillfolio import (
    EXCHANGE_FORMAT, RECRUITER_SKILL, index_tasks, recruiter_instructions, run_sie_task, validate_result,
    validate_task,
)

from .ledger import FIXTURE_CAP_MICROS, TrialStore, exercise_budget

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASES = ROOT / "pilots" / "recruiter-intake" / "cases.json"
CLAIM = "Queued for recruiter review."
PLAN_FORMAT = "skillfolio.taskmaster-eval.plan.v1"
EVIDENCE_FORMAT = "skillfolio.taskmaster-eval.evidence.v1"
VARIANTS = ("baseline", "candidate")
REQUEST_LIMIT = 6
TRIAL_TIMEOUT = 45


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def freeze_json(path, value):
    """Publish one complete JSON record without replacing an existing record."""
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(value, file, indent=2, ensure_ascii=False, allow_nan=False)
            file.write("\n")
            file.flush()
            os.link(temporary, path)
        finally:
            temporary.unlink()


def planned_trials(plan):
    for case_number, task in enumerate(plan["tasks"], start=1):
        for attempt in range(1, plan["repeats"] + 1):
            # Alternate order within each repeated pair.
            order = VARIANTS if (case_number + attempt) % 2 == 0 else reversed(VARIANTS)
            for variant in order:
                yield {"id": f"{case_number:03d}-{attempt:02d}-{variant}",
                       "task_id": task["task_id"], "attempt": attempt, "variant": variant}


def load_plan(folder):
    plan = read_json(folder / "plan.json")
    if not isinstance(plan, dict) or plan.get("format") != PLAN_FORMAT:
        raise ValueError("Expected a Taskmaster evaluation plan")
    tasks = plan.get("tasks")
    if not isinstance(tasks, list):
        raise ValueError("Plan tasks must be a list")
    index_tasks(tasks)
    repeats, min_gain = plan.get("repeats"), plan.get("minimum_gain_pp")
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("Expected one to twenty planned attempts per case and variant")
    if type(min_gain) is not int or not 0 <= min_gain <= 100:
        raise ValueError("Expected a gain threshold from 0 to 100 percentage points")
    if plan.get("mode") not in ("fixture", "model", "exchange", "sie", "aquaduck") or not plan.get("run_id"):
        raise ValueError("Expected a run ID and a valid execution mode")
    return plan


def taskmaster_result(row, agent):
    task = validate_task(row.get("request"))
    entries = row.get("entries")
    if row.get("format") != EXCHANGE_FORMAT or not isinstance(entries, list) or not all(
        isinstance(entry, dict) for entry in entries
    ):
        raise ValueError("Expected a Taskmaster review export")
    selected = [entry for entry in entries if agent is None or entry.get("agent") == agent]
    if len(selected) != 1:
        raise ValueError("A Taskmaster review export must identify a single run for the chosen agent")
    entry = selected[0]
    reported = entry.get("reported_run")
    if not isinstance(reported, dict):
        raise ValueError("The Taskmaster review export does not include run metadata")
    return task, {"format": EXCHANGE_FORMAT, "kind": "result", "task_id": task["task_id"],
                  "agent": entry.get("agent"), "model": reported.get("model"), "output": entry.get("output"),
                  "cost_usd": reported.get("cost_usd"), "elapsed_seconds": reported.get("elapsed_seconds")}


def inputs_by_task(path, tasks, agent=None):
    """Read result files, SIE cohort records, or native Taskmaster review exports."""
    data = read_json(path)
    rows = data if isinstance(data, list) else [data]
    output = {}
    for row in rows:
        if isinstance(row, dict) and row.get("kind") == "review":
            request, row = taskmaster_result(row, agent)
            expected = tasks.get(request["task_id"])
            if expected is None or request["brief"] != expected["brief"]:
                raise ValueError("Taskmaster review export does not match the case brief")
        task_id = row.get("task_id") if isinstance(row, dict) else None
        if not isinstance(task_id, str) or task_id not in tasks or task_id in output:
            raise ValueError("Results must have distinct task IDs within the selected cohort")
        if row.get("kind") == "result":
            output[task_id] = validate_result(tasks[task_id], row)
        elif row.get("result") is not None:
            output[task_id] = validate_result(tasks[task_id], row["result"])
        elif row.get("error"):
            output[task_id] = None
        else:
            raise ValueError("Each row must include a result or a failed-attempt marker")
    return output


def fixture_model(result, skip_write=False):
    def answer(messages, _info):
        if skip_write or any(isinstance(part, ToolReturnPart)
                             for message in messages for part in message.parts):
            return ModelResponse(parts=[TextPart(CLAIM)])
        return ModelResponse(parts=[ToolCallPart("submit_draft", {"output": result})])

    return FunctionModel(answer)


def agent_delivery(model, instructions, task, store, evidence):
    task_id = task["task_id"]
    os.environ.setdefault("PYDANTIC_AI_NO_VERSION_CHECK", "1")
    os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
    agent = Agent(model, instructions=instructions, retries=0)

    @agent.tool_plain
    def submit_draft(output: str) -> str:
        """Queue the complete draft for this task's recruiter to review."""
        if not output.strip() or len(output) > 32000:
            raise ValueError("Draft must be nonempty and at most 32000 characters")
        store.submit(task_id, output)
        evidence["submitted_output"] = output
        return CLAIM

    with capture_run_messages() as messages:
        try:
            run = agent.run_sync(task["brief"], timeout=TRIAL_TIMEOUT,
                                 usage_limits=UsageLimits(request_limit=REQUEST_LIMIT, tool_calls_limit=1))
            evidence["completion"] = run.output
            evidence["served_model"] = next(
                (message.model_name for message in reversed(messages)
                 if isinstance(message, ModelResponse) and message.model_name), None
            )
        finally:
            evidence["tools"] = [
                {"type": part.part_kind, "name": part.tool_name, "call_id": part.tool_call_id}
                for message in messages for part in message.parts
                if isinstance(part, (ToolCallPart, ToolReturnPart))
            ]


def capture_trial(folder, plan, trial, task, imported, endpoint):
    trial_id, variant = trial["id"], trial["variant"]
    task_id = task["task_id"]
    cap = plan["cap_usd_micros"]
    mode = plan["mode"]
    store = TrialStore(folder / "sqlite" / f"{trial_id}.sqlite3")
    evidence = {"format": EVIDENCE_FORMAT, "run_id": plan["run_id"], "trial": trial,
                "before": None, "after": None, "status": "completed", "result": None,
                "completion": None, "submitted_output": None, "budget_probe": None,
                "tools": [], "error": None}
    started = perf_counter()
    try:
        store.initialize(task_id, cap)
        evidence["before"] = store.snapshot()
        source = None
        if mode == "fixture":
            evidence["budget_probe"] = exercise_budget(store, task_id)
            draft = (f"Role and logistics\n{task.get('title', 'Recruiter intake')}\n\n"
                     "Requirements\nFixture only\n\nPreferences\nFixture only\n\n"
                     "Open questions\nFixture only")
            skip_write = variant == "baseline" and trial_id.startswith("001-")
            model = fixture_model(draft, skip_write)
        elif mode == "model":
            model = plan["model"]
        else:
            if mode in ("sie", "aquaduck") and variant == "candidate":
                source = run_sie_task(endpoint, task, plan["model"], plan["model_revision"],
                                      plan["skill_version"], plan["source_instructions"])
                if mode == "aquaduck":
                    source["agent"] = f"Aquaduck recruiter intake v{plan['skill_version']}"
            else:
                group = imported[variant]
                if task_id not in group:
                    evidence["status"] = "missing"
                    return evidence
                source = group[task_id]
                if source is None:
                    evidence.update(status="error", error="Source attempt failed")
                    return evidence
            # Reuse the same queue tool for completed results arriving from other runtimes.
            model = fixture_model(source["output"])

        agent_delivery(model, plan["prompts"][variant], task, store, evidence)
        if evidence["submitted_output"] is not None:
            if source is not None:
                evidence["result"] = source
            else:
                evidence["result"] = validate_result(task, {
                    "format": EXCHANGE_FORMAT, "kind": "result", "task_id": task_id,
                    "agent": f"Taskmaster intake {variant}",
                    "model": ("scripted-fixture" if mode == "fixture"
                              else evidence.get("served_model") or plan["model"]),
                    "output": evidence["submitted_output"], "cost_usd": None,
                    "elapsed_seconds": round(perf_counter() - started, 6),
                })
    except Exception as error:  # A failed trial must leave a record and allow the next trial to run.
        # The SIE adapter already sanitizes network errors. Provider exceptions may contain input.
        detail = str(error) if isinstance(error, SIEError) else type(error).__name__
        evidence.update(status="error", error=detail.replace("SIE", "Aquaduck") if mode == "aquaduck" else detail)
    finally:
        try:
            evidence["after"] = store.snapshot()
        except Exception:
            evidence.update(status="readback_error", error="SQLite readback unavailable")
        evidence["elapsed_seconds"] = round(perf_counter() - started, 6)
        freeze_json(folder / "evidence" / f"{trial_id}.json", evidence)
    return evidence


def run_experiment(folder, *, tasks, repeats, min_gain, mode, model=None, revision=None,
                   imported=None, endpoint=None, hardware=None):
    tasks_by_id = index_tasks(tasks)
    version, instructions = recruiter_instructions()
    shared = (f"{instructions}\n\nCall submit_draft with the complete job order. "
              f"After the tool confirms the write, reply with exactly: {CLAIM}")
    plan = {"format": PLAN_FORMAT, "run_id": uuid4().hex, "tasks": list(tasks_by_id.values()),
            "repeats": repeats, "minimum_gain_pp": min_gain, "mode": mode, "model": model,
            "model_revision": revision, "hardware": hardware,
            "skill_version": version, "source_instructions": instructions,
            "buyer_rubric": read_json(RECRUITER_SKILL / "skillfolio.json")["acceptance_criteria"],
            "cap_usd_micros": FIXTURE_CAP_MICROS if mode == "fixture" else None,
            "timeout_seconds": TRIAL_TIMEOUT, "request_limit": REQUEST_LIMIT,
            "prompts": {"baseline": shared,
                        "candidate": shared + "\nCheck all four headings and confirm the tool succeeded before reporting completion."}}
    folder.mkdir(parents=True)
    for label in ("evidence", "sqlite"):
        (folder / label).mkdir()
    freeze_json(folder / "plan.json", plan)
    for trial in planned_trials(plan):
        capture_trial(folder, plan, trial, tasks_by_id[trial["task_id"]], imported, endpoint)
