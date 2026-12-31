"""Build blinded reviewer packets and reuse Skillfolio's buyer economics."""

from pathlib import Path
from tempfile import mkdtemp
from uuid import uuid4

from skillfolio import compare, validate_result

from .grade import grade_run, load_evidence
from .run import freeze_json, load_plan, planned_trials, read_json


def review_packet(folder, report=None):
    plan = load_plan(folder)
    if report is None:
        report, _ = grade_run(folder)
    packet_dir = Path(mkdtemp(prefix="review-", dir=folder))
    exchange = packet_dir / "taskmaster-results"
    exchange.mkdir()
    tasks = {task["task_id"]: task for task in plan["tasks"]}
    grades = {row["id"]: row for row in report["trials"]}
    mapping, drafts = {}, []
    for trial in planned_trials(plan):
        row = grades[trial["id"]]
        if row.get("status") != "completed" or not all(
            row["checks"].get(check, {}).get("value") is True
            for check in ("persisted_draft", "permitted_writes")
        ):
            continue
        item, _ = load_evidence(folder, plan, trial)
        task = tasks[trial["task_id"]]
        result = validate_result(task, item["result"])
        label = uuid4().hex[:16]
        mapping[label] = trial["id"]
        drafts.append({"review_id": label, "task_id": task["task_id"],
                       "brief": task["brief"], "draft": result["output"]})
        freeze_json(exchange / f"{trial['id']}.json", result)
    drafts.sort(key=lambda draft: (draft["task_id"], draft["review_id"]))
    freeze_json(packet_dir / "packet.json", {"run_id": plan["run_id"], "skill_version": plan["skill_version"],
                                             "rubric": plan.get("buyer_rubric", []), "drafts": drafts})
    freeze_json(packet_dir / "key.json", {"run_id": plan["run_id"], "review_ids": mapping})
    template = [{"review_id": row["review_id"], "decision": None, "first_pass_accepted": None,
                 "review_minutes": None, "correction_minutes": None, "time_to_approval_seconds": None}
                for row in drafts]
    freeze_json(packet_dir / "reviews-template.json", template)
    return packet_dir


def buyer_metrics(folder, key_path, reviews_path, hourly_rate, costs_path=None):
    plan = load_plan(folder)
    if plan["mode"] == "fixture" or plan["repeats"] != 1:
        raise ValueError("Buyer metrics require a single paired assignment per task with real draft evidence")
    key = read_json(key_path)
    trials = {trial["id"]: trial for trial in planned_trials(plan)}
    mapping = key["review_ids"]
    if (key["run_id"] != plan["run_id"] or len(set(mapping.values())) != len(mapping)
            or not set(mapping.values()) <= trials.keys()):
        raise ValueError("Review key does not match the frozen run")
    review_rows = read_json(reviews_path)
    reviews = {row["review_id"]: row for row in review_rows}
    if len(reviews) != len(review_rows) or not reviews.keys() <= mapping.keys():
        raise ValueError("Review IDs must be unique and match the blinded packet")
    costs = read_json(costs_path) if costs_path else {}
    if not isinstance(costs, dict) or not costs.keys() <= trials.keys():
        raise ValueError("Cost records must be keyed by planned trial ID")
    labels = {trial_id: label for label, trial_id in mapping.items()}
    rows, pending = [], []
    for trial_id, trial in trials.items():
        evidence, _ = load_evidence(folder, plan, trial)
        if evidence is None or evidence["status"] in ("missing", "readback_error"):
            pending.append(trial_id)
            continue
        cost = costs.get(trial_id, {})
        label = labels.get(trial_id)
        if label is None:
            # A completed, persisted draft needs a real recruiter decision.
            if evidence["status"] == "completed" and evidence.get("result") is not None:
                pending.append(trial_id)
                continue
            review = {"decision": "no_delivery", "first_pass_accepted": False,
                      "review_minutes": 0, "correction_minutes": 0, "time_to_approval_seconds": None}
            result = None
            earlier = cost.get("earlier_run_costs_usd", [None])
        else:
            review = reviews.get(label)
            if review is None or review.get("decision") is None:
                pending.append(trial_id)
                continue
            result = dict(evidence["result"])
            if "execution_cost_usd" in cost:
                result["cost_usd"] = cost["execution_cost_usd"]
            earlier = cost.get("earlier_run_costs_usd", [])
        rows.append({"configuration": trial["variant"], "task_id": trial["task_id"], "result": result,
                     "review": review, "earlier_run_costs_usd": earlier})
    metrics = None if pending else compare(plan["tasks"], rows, hourly_rate)
    return {"run_id": plan["run_id"], "scheduled": len(trials), "recorded": len(rows), "pending": pending,
            "loaded_hourly_rate_usd": str(hourly_rate), "metrics": metrics, "review_records": rows}
