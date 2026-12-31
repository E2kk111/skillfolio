"""Compare two Taskmaster intake configurations and verify a task-wide budget."""

import argparse
import json
import os
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sie_runner import DEFAULT_MODEL, SIEClient
from skillfolio import index_tasks, nonnegative

from .grade import grade_run
from .review import buyer_metrics, review_packet
from .run import DEFAULT_CASES, freeze_json, inputs_by_task, read_json, run_experiment


def capture(options):
    tasks = index_tasks(read_json(options.cases))
    selection = list(tasks.values())[:options.limit]
    if not selection or (options.limit is not None and options.limit < 1):
        raise ValueError("The selected cohort must include at least one brief")
    imported, client = {}, None
    mode, model = "fixture", None
    if options.baseline_results:
        imported["baseline"] = inputs_by_task(options.baseline_results, tasks, options.baseline_agent)
        if options.candidate_results:
            mode = "exchange"
            imported["candidate"] = inputs_by_task(options.candidate_results, tasks)
        elif options.sie_url:
            mode, model = "sie", options.endpoint_model or DEFAULT_MODEL
            client = SIEClient(options.sie_url, options.timeout, os.environ.get("SIE_API_KEY"))
        elif options.aquaduck_url:
            if not options.endpoint_model:
                raise ValueError("Supply the exact served Aquaduck model ID with --endpoint-model")
            mode, model = "aquaduck", options.endpoint_model
            client = SIEClient(options.aquaduck_url, options.timeout, os.environ.get("AQUADUCK_API_KEY"),
                               completion_options={"stream": False})
        else:
            raise ValueError("Baseline results require candidate results or an endpoint")
    elif options.candidate_results or options.sie_url or options.aquaduck_url:
        raise ValueError("Supply --baseline-results from the existing extractor")
    elif options.model:
        mode, model = "model", options.model
    if options.model and mode not in ("model", "fixture"):
        raise ValueError("Use either a model prompt experiment or an extractor benchmark")

    repeats = options.repeats if options.repeats is not None else (2 if mode in ("fixture", "model") else 1)
    if not 1 <= repeats <= 20 or (mode not in ("fixture", "model") and repeats != 1):
        raise ValueError("Use 1–20 repeats for prompt experiments or one paired assignment for imported results")
    if not 0 <= options.minimum_gain_pp <= 100:
        raise ValueError("Minimum gain must be from 0 to 100 percentage points")
    run_experiment(options.out, tasks=selection, repeats=repeats, min_gain=options.minimum_gain_pp,
                   mode=mode, model=model, revision=options.model_revision, imported=imported,
                   endpoint=client, hardware=options.hardware)


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="freeze the plan, execute the schedule and grade the evidence")
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    run.add_argument("--limit", type=int)
    run.add_argument("--repeats", type=int)
    run.add_argument("--minimum-gain-pp", type=int, default=10)
    run.add_argument("--model", help="same Pydantic AI model for both prompt versions")
    run.add_argument("--baseline-results", type=Path)
    run.add_argument("--baseline-agent", help="exact agent name when a Taskmaster export has several submissions")
    candidate = run.add_mutually_exclusive_group()
    candidate.add_argument("--candidate-results", type=Path)
    candidate.add_argument("--aquaduck-url", help="authorized Aquaduck OpenAI-compatible base URL")
    candidate.add_argument("--sie-url", help="authorized Superlinked SIE base URL")
    run.add_argument("--endpoint-model")
    run.add_argument("--model-revision")
    run.add_argument("--hardware", help="runtime build, hardware and quantization used for the run")
    run.add_argument("--timeout", type=float, default=45, help="HTTP timeout for an imported endpoint draft")
    run.add_argument("--gate", action="store_true")
    grade = commands.add_parser("grade", help="apply the current graders to frozen evidence")
    grade.add_argument("run", type=Path)
    grade.add_argument("--gate", action="store_true")
    packet = commands.add_parser("packet", help="export verified drafts and a blinded review packet")
    packet.add_argument("run", type=Path)
    buyer = commands.add_parser("buyer-metrics", help="join blinded decisions and count cost and review time")
    buyer.add_argument("run", type=Path)
    buyer.add_argument("--key", type=Path, required=True)
    buyer.add_argument("--reviews", type=Path, required=True)
    buyer.add_argument("--costs", type=Path)
    buyer.add_argument("--hourly-rate", required=True)
    buyer.add_argument("--out", type=Path, required=True)
    return root


def main():
    cli = parser()
    options = cli.parse_args()
    try:
        if options.command == "buyer-metrics":
            rate = nonnegative(Decimal(options.hourly_rate), "loaded hourly rate")
            results = buyer_metrics(options.run, options.key, options.reviews, rate, options.costs)
            freeze_json(options.out, results)
            print(json.dumps({key: value for key, value in results.items() if key != "review_records"}, indent=2))
            return
        if options.command == "packet":
            print(review_packet(options.run))
            return
        if options.command == "run":
            capture(options)
        folder = options.out if options.command == "run" else options.run
        report, report_folder = grade_run(folder)
        print(f"{report['decision'].upper()}  {report_folder / 'comparison.md'}")
        if options.command == "run":
            print(f"Review packet  {review_packet(folder, report) / 'packet.json'}")
        if options.gate:
            cli.exit({"accept": 0, "reject": 1, "undecided": 2}[report["decision"]])
    except (ValueError, TypeError, KeyError, OSError, InvalidOperation) as error:
        cli.exit(3, f"Error: {error}\n")


if __name__ == "__main__":
    main()
