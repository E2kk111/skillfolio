"""Validate Skillfolio results and compare a completed pilot cohort."""

import argparse
import json
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from statistics import median

EXCHANGE_FORMAT = "skillfolio.exchange.v1"
MAX_NUMBER = Decimal("9007199254740991")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"), parse_float=Decimal)


def record(value, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    return value


def required_text(value, label, maximum):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(f"{label} must be nonempty text of at most {maximum} characters")
    return value


def nonnegative(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ValueError(f"{label} must be a number")
    number = Decimal(str(value))
    if not number.is_finite() or not 0 <= number <= MAX_NUMBER:
        raise ValueError(f"{label} must be a finite nonnegative number")
    return number


def nullable_number(value, label):
    return None if value is None else nonnegative(value, label)


def validate_task(task):
    task = record(task, "task")
    if task.get("format") != EXCHANGE_FORMAT or task.get("kind") != "task":
        raise ValueError("expected a skillfolio.exchange.v1 task")
    required_text(task.get("task_id"), "task ID", 180)
    required_text(task.get("brief"), "brief", 32000)
    return task


def validate_result(task, result):
    task = validate_task(task)
    result = record(result, "result")
    if result.get("format") != EXCHANGE_FORMAT or result.get("kind") != "result":
        raise ValueError("expected a skillfolio.exchange.v1 result")
    if result.get("task_id") != task["task_id"]:
        raise ValueError("result task ID does not match the buyer's task")
    required_text(result.get("agent"), "agent and version", 180)
    required_text(result.get("model"), "model and version", 180)
    required_text(result.get("output"), "output", 32000)
    for key in ("cost_usd", "elapsed_seconds"):
        if key not in result:
            raise ValueError(f"include {key} or set it to null")
        nullable_number(result[key], key)
    return result


def read_review(task, row):
    result = row.get("result")
    review = record(row.get("review"), "review")
    decision = review.get("decision")
    if decision not in ("accepted", "rejected", "no_delivery"):
        raise ValueError("review decision must be accepted, rejected, or no_delivery")
    if (result is None) != (decision == "no_delivery"):
        raise ValueError("a delivered result is required for acceptance or rejection")

    costs = row.get("earlier_run_costs_usd")
    if not isinstance(costs, list):
        raise ValueError("earlier_run_costs_usd must be a list")
    attempt_costs = [nullable_number(cost, "attempt cost") for cost in costs]
    if result is None:
        if not attempt_costs:
            raise ValueError("record the costs of attempted runs for a task with no delivery")
    else:
        result = validate_result(task, result)
        attempt_costs.append(nullable_number(result["cost_usd"], "result cost"))

    first_pass = review.get("first_pass_accepted")
    review_minutes = nonnegative(review.get("review_minutes"), "review minutes")
    correction_minutes = nonnegative(review.get("correction_minutes"), "correction minutes")
    if type(first_pass) is not bool:
        raise ValueError("first_pass_accepted must be true or false")
    if first_pass and (decision != "accepted" or correction_minutes != 0):
        raise ValueError("first-pass acceptance requires approval without corrections")
    time_to_approval = nullable_number(review.get("time_to_approval_seconds"), "time to approval")
    if (time_to_approval is not None) != (decision == "accepted"):
        raise ValueError("time to approval is required only for an accepted result")

    return {
        "first_pass": first_pass,
        "time_to_approval": time_to_approval,
        "review_minutes": review_minutes,
        "correction_minutes": correction_minutes,
        "attempt_costs": attempt_costs,
    }


def summarize(rows, hourly_rate):
    approval_times = [
        row["time_to_approval"] for row in rows if row["time_to_approval"] is not None
    ]
    count = len(approval_times)
    first_pass_count = sum(row["first_pass"] for row in rows)
    review_minutes = sum(row["review_minutes"] for row in rows)
    correction_minutes = sum(row["correction_minutes"] for row in rows)
    labor_cost = (review_minutes + correction_minutes) * hourly_rate / Decimal(60)
    costs = [cost for row in rows for cost in row["attempt_costs"]]
    missing = costs.count(None)
    execution_cost = sum((cost for cost in costs if cost is not None), Decimal(0))
    return {
        "assigned_tasks": len(rows),
        "accepted_briefs": count,
        "first_pass_approvals": first_pass_count,
        "first_pass_acceptance_rate": first_pass_count / len(rows),
        "median_time_to_approval_seconds": float(median(approval_times)) if count else None,
        "review_minutes": float(review_minutes),
        "correction_minutes": float(correction_minutes),
        "known_run_cost_usd": f"{execution_cost:.4f}",
        "runs_with_unknown_cost": missing,
        "review_and_correction_cost_usd": f"{labor_cost:.4f}",
        "total_cost_per_accepted_brief_usd": (
            f"{(execution_cost + labor_cost) / count:.4f}" if count and not missing else None
        ),
    }


def compare(tasks, reviews, hourly_rate):
    hourly_rate = nonnegative(hourly_rate, "hourly rate")
    if isinstance(tasks, dict):
        tasks = [tasks]
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("tasks must contain at least one task")
    if not isinstance(reviews, list) or not reviews:
        raise ValueError("reviews must contain at least one comparison row")

    tasks_by_id = {}
    for task in tasks:
        task = validate_task(task)
        if task["task_id"] in tasks_by_id:
            raise ValueError("task IDs must be unique")
        tasks_by_id[task["task_id"]] = task

    groups = defaultdict(dict)
    for row in reviews:
        row = record(row, "comparison row")
        name = required_text(row.get("configuration"), "configuration", 180)
        task_id = required_text(row.get("task_id"), "comparison task ID", 180)
        if task_id not in tasks_by_id:
            raise ValueError(f"{name} references an unknown task: {task_id}")
        if task_id in groups[name]:
            raise ValueError(f"{name} repeats task {task_id}")
        groups[name][task_id] = read_review(tasks_by_id[task_id], row)

    summaries = {}
    for name, rows in groups.items():
        missing = tasks_by_id.keys() - rows.keys()
        if missing:
            raise ValueError(f"{name} is missing completed records for {', '.join(sorted(missing))}")
        summaries[name] = summarize(rows.values(), hourly_rate)
    return summaries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate-result", help="check a result against a buyer task")
    validate.add_argument("task")
    validate.add_argument("result")
    comparison = commands.add_parser("compare", help="report cost and acceptance for a matched cohort")
    comparison.add_argument("--tasks", required=True)
    comparison.add_argument("--reviews", required=True)
    comparison.add_argument("--hourly-rate", required=True)
    args = parser.parse_args()
    try:
        if args.command == "validate-result":
            result = validate_result(read_json(args.task), read_json(args.result))
            print(f"Valid result for {result['task_id']}")
        else:
            summaries = compare(read_json(args.tasks), read_json(args.reviews), Decimal(args.hourly_rate))
            print(json.dumps(summaries, indent=2))
    except (ValueError, OSError, InvalidOperation) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
