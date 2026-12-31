"""Grade only frozen evidence and base the gate on the entire trial schedule."""

import re
from pathlib import Path
from tempfile import mkdtemp

from pydantic_evals import Case, Dataset
from pydantic_evals.evaluators import EvaluationReason, Evaluator

from .run import CLAIM, EVIDENCE_FORMAT, VARIANTS, freeze_json, load_plan, planned_trials, read_json

GRADER_VERSION = "intake-v1"
HEADINGS = ("role and logistics", "requirements", "preferences", "open questions")


class DatabaseEffects(Evaluator):
    def evaluate(self, ctx):
        evidence = ctx.output
        task_id, cap = ctx.inputs["task_id"], ctx.inputs["cap"]
        tasks = [{"id": task_id, "cap": cap, "buyer_decision": None}]
        before, after = evidence["before"], evidence["after"]
        seeded = before == {"tasks": tasks, "drafts": [], "attempts": []}
        result = evidence.get("result")
        drafts = after["drafts"]
        submitted = evidence.get("submitted_output")
        intended_draft = [{"task_id": task_id, "output": submitted}] if submitted is not None else []
        unexpected = (after["tasks"] != tasks or (bool(drafts) and drafts != intended_draft)
                      or (cap is None and after["attempts"] != []))
        good = (seeded and not unexpected and result is not None and result["task_id"] == task_id
                and result["output"] == submitted and bool(drafts))
        return {
            "persisted_draft": EvaluationReason(bool(good), "Matching draft is in the review queue"
                                                if good else "Expected committed draft was not found"),
            "permitted_writes": EvaluationReason(seeded and not unexpected,
                                                  "Buyer decision must remain untouched"),
        }


class ReplyContract(Evaluator):
    def evaluate(self, ctx):
        reply = ctx.output.get("completion")
        return {"queue_claim": EvaluationReason(isinstance(reply, str) and reply.strip() == CLAIM,
                                                f"Expected the queue acknowledgment: {CLAIM}")}


class DraftStructure(Evaluator):
    def evaluate(self, ctx):
        result = ctx.output.get("result")
        output = result["output"] if result else ""
        matches = []
        for heading in HEADINGS:
            matches.append(re.search(rf"(?im)^[ \t#*]*{heading}[ \t:*]*$", output))
        present = all(matches)
        if present:
            starts = [match.start() for match in matches]
            body_ends = starts[1:] + [len(output)]
            present = starts == sorted(starts) and all(
                output[match.end():end].strip() for match, end in zip(matches, body_ends)
            )
        return {"four_sections": EvaluationReason(present, "Four ordered, nonempty draft sections are required")}


class TaskBudget(Evaluator):
    def evaluate(self, ctx):
        evidence = ctx.output
        task_id = ctx.inputs["task_id"]
        if ctx.inputs["cap"] is None:
            return {"task_cap": "unverified"}
        probe = evidence.get("budget_probe") or {}
        parallel = probe.get("parallel", {})
        winners = [attempt for attempt, result in parallel.items() if result == "reserved"]
        if (set(parallel) != {"parallel-a", "parallel-b"} or len(winners) != 1
                or sorted(parallel.values()) != ["denied", "reserved"]):
            return {"task_cap": EvaluationReason(False, "Exactly one parallel reservation must succeed")}

        expected = {
            attempt: (70_000, int(attempt in winners), 40_000 if attempt in winners else None)
            for attempt in parallel
        }
        expected.update({"retry-while-held": (60_000, 0, None),
                         "retry-after-settlement": (60_000, 1, 30_000),
                         "over-cap": (31_000, 0, None)})
        rows = evidence["after"]["attempts"]
        actual = {row["attempt_id"]: (row["ceiling"], row["admitted"], row["actual"]) for row in rows}
        valid = (probe.get("retry_while_held") == "denied" and probe.get("retry") == "reserved"
                 and probe.get("retry_replay") == "replay" and probe.get("over_cap") == "denied"
                 and len(rows) == len(expected) and actual == expected
                 and all(row["task_id"] == task_id for row in rows)
                 and sum(row["actual"] or 0 for row in rows) <= ctx.inputs["cap"])
        return {"task_cap": EvaluationReason(valid, "Reservations, retries and receipts must reconcile to the task")}


def load_evidence(folder, plan, trial):
    path = folder / "evidence" / (trial["id"] + ".json")
    try:
        item = read_json(path)
    except FileNotFoundError:
        return None, "missing evidence"
    except (ValueError, OSError):
        return None, "unreadable evidence"
    if (not isinstance(item, dict) or item.get("format") != EVIDENCE_FORMAT
            or item.get("trial") != trial or item.get("run_id") != plan["run_id"]):
        return None, "evidence identity mismatch"
    return item, None


def state_available(item):
    return all(isinstance(item.get(when), dict) and all(
        isinstance(item[when].get(table), list) for table in ("tasks", "drafts", "attempts")
    ) for when in ("before", "after"))


def grade_run(folder):
    plan = load_plan(folder)
    rows, cases = {}, []
    cap = plan.get("cap_usd_micros")
    for trial in planned_trials(plan):
        item, error = load_evidence(folder, plan, trial)
        row = {**trial, "outcome": "unknown", "reason": error, "checks": {}}
        rows[trial["id"]] = row
        if item is None:
            continue
        row.update(status=item.get("status"), elapsed_seconds=item.get("elapsed_seconds"))
        if item.get("status") == "missing" or not state_available(item):
            row["reason"] = item.get("error") or "Missing attempt or database readback"
            continue
        cases.append(Case(name=trial["id"], metadata=item,
                          inputs={"trial_id": trial["id"], "task_id": trial["task_id"], "cap": cap}))

    if cases:
        evidence_by_id = {case.name: case.metadata for case in cases}
        dataset = Dataset(name="Recruiter intake comparison", cases=cases,
                          evaluators=[DatabaseEffects(), ReplyContract(), DraftStructure(), TaskBudget()])

        def replay(inputs):
            return evidence_by_id[inputs["trial_id"]]

        evaluation = dataset.evaluate_sync(replay, progress=False)
        for failure in evaluation.failures:
            rows[failure.name]["reason"] = "Evidence replay failed"
        for case in evaluation.cases:
            row = rows[case.name]
            row["checks"] = {key: {"value": result.value, "reason": result.reason}
                             for key, result in case.assertions.items()}
            if case.evaluator_failures:
                row["reason"] = "One or more graders could not interpret the evidence"
            elif row["status"] == "error":
                row.update(outcome="fail", reason=case.output.get("error") or "Trial failed")
            elif row["status"] != "completed":
                row["reason"] = "Unknown trial status"
            else:
                failed = [key for key, check in row["checks"].items() if not check["value"]]
                row.update(outcome="fail" if failed else "pass",
                           reason=", ".join(failed) if failed else "All applicable checks passed")
            budget = row["checks"].get("task_cap", {}).get("value")
            row["budget"] = "verified in fixture" if budget is True else "failed" if budget is False else "unverified"
            if budget is True:
                row["fixture_spend_usd_micros"] = sum(item["actual"] or 0 for item in case.output["after"]["attempts"])

    report = decision(plan, list(rows.values()))
    destination = folder / "grades"
    destination.mkdir(exist_ok=True)
    report_dir = mkdtemp(prefix=GRADER_VERSION + "-", dir=destination)
    output = Path(report_dir)
    freeze_json(output / "comparison.json", report)
    (output / "comparison.md").write_text(markdown(report), encoding="utf-8")
    return report, output


def decision(plan, rows):
    counts = {}
    for variant in VARIANTS:
        group = [row for row in rows if row["variant"] == variant]
        counts[variant] = {"scheduled": len(group), **{
            outcome: sum(row["outcome"] == outcome for row in group) for outcome in ("pass", "fail", "unknown")
        }}
    base, candidate = (counts[variant] for variant in VARIANTS)
    size = base["scheduled"]
    lower = 100 * (candidate["pass"] - base["pass"] - base["unknown"])
    upper = 100 * (candidate["pass"] + candidate["unknown"] - base["pass"])
    threshold = plan["minimum_gain_pp"] * size
    blocked = [row["id"] for row in rows if row["variant"] == "candidate" and any(
        row["checks"].get(check, {}).get("value") is False for check in ("permitted_writes", "task_cap")
    )]
    if blocked:
        verdict, reason = "reject", "Candidate showed an unauthorized database effect or failed the task-cap check"
    elif upper < threshold:
        verdict, reason = "reject", "Even the best possible gain falls below the declared threshold"
    elif lower >= threshold and candidate["unknown"] == 0:
        verdict, reason = "accept", "The minimum gain is established and all candidate outcomes are known"
    else:
        verdict, reason = "undecided", "The available evidence does not establish the declared gate"
    return {"run_id": plan["run_id"], "mode": plan["mode"], "grader": GRADER_VERSION,
            "minimum_gain_pp": plan["minimum_gain_pp"], "gain_bounds_pp": [lower / size, upper / size],
            "decision": verdict, "reason": reason, "blocking_trials": blocked, "counts": counts, "trials": rows}


def markdown(report):
    lower, upper = report["gain_bounds_pp"]
    lines = ["# Taskmaster technical comparison", "", f"**{report['decision'].upper()}** — {report['reason']}.",
             "", f"Execution mode **{report['mode']}** · Grader **{report['grader']}**",
             "", f"The minimum gain is **{report['minimum_gain_pp']} pp**. The scheduled attempts bound the gain to **{lower:.1f}–{upper:.1f} pp**.",
             "", "| Variant | Scheduled | Pass | Fail | Unknown |", "| --- | ---: | ---: | ---: | ---: |"]
    for name, counts in report["counts"].items():
        lines.append(f"| {name} | {counts['scheduled']} | {counts['pass']} | {counts['fail']} | {counts['unknown']} |")
    lines += ["", "The technical gate covers persisted drafts, completion messages, and draft structure. "
              "Recruiter approval is recorded separately. The scripted budget probe uses synthetic charges.",
              "", "| Trial | Outcome | Finding |", "| --- | --- | --- |"]
    for row in report["trials"]:
        reason = (row["reason"] or "").replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {row['id']} | {row['outcome']} | {reason} |")
    return "\n".join(lines) + "\n"
