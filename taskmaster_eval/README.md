# Taskmaster agent comparison

Run the existing recruiter intake skill against two configurations. Each attempt gets a fresh SQLite database. The agent can queue a job order for review and the recruiter decides whether it meets the brief. A read-only connection checks what committed, including whether the buyer decision stayed untouched. Pydantic Evals scores the saved database state, the completion message, the draft structure, and the synthetic budget probe.

## Run the synthetic comparison

Run these commands from the repository root with Python 3.11 or newer.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r taskmaster_eval/requirements.txt
.venv/bin/python -m unittest discover -s tests
.venv/bin/python -m unittest taskmaster_eval.test_pipeline
.venv/bin/python -m taskmaster_eval run --out /tmp/taskmaster-fixture --gate
```

The default runs two attempts per configuration for each of the ten fictional briefs. The scripted baseline claims it queued the first draft without writing it. The two configurations use the same completion message. The stored database states establish which draft actually reached the queue. The scripted drafts and charges exercise the checks before a live model or recruiter is involved.

| Record | Contents |
| --- | --- |
| `plan.json` | Cases, configurations, exact instructions, repetitions, and minimum improvement needed |
| `sqlite/` and `evidence/` | One database and one JSON record per trial with before and after snapshots, tool events, completion or error, and runtime |
| `grades/` | Versioned JSON and Markdown comparisons |
| `review-*/` | Blinded review packet, review template, key, and standalone Skillfolio results for Taskmaster import |

Run `python -m taskmaster_eval grade /tmp/taskmaster-fixture --gate` to apply the current graders to frozen evidence. Each scheduled trial contributes a pass, fail, or unknown. The gate uses a minimum gain of 10 percentage points by default. It rejects a candidate with an unauthorized database effect, a failed fixture budget check, or a gain that cannot meet the threshold even if missing evidence favors the candidate. It accepts when the worst-case gain meets the threshold and every candidate outcome is known. The remaining outcome is undecided. `--gate` exits `0`, `1`, or `2` for these three outcomes and `3` for invalid input. The result describes the scheduled cases. Broader performance requires a fresh, held-out cohort.

To compare both prompt versions on a configured tool-capable model, add `--model` with its Pydantic AI provider and model identifier. Select a fresh output folder for each experiment.

## Run the Aquaduck pilot

Use Aquaduck's [local OpenAI-compatible API](https://github.com/supermodel-labs/aqd/blob/main/docs/getting-started.md) on supported hardware you control. Use only fictional briefs in this benchmark. In Taskmaster, export the task and the review record after running the existing extractor. Supply the task export to `--cases` and the review export to `--baseline-results`. For a cohort, use arrays of task and review objects. If the review includes other agents, add `--baseline-agent` with the exact extractor name. The runner also accepts standalone results. A failed extractor attempt can be recorded as an object with `task_id`, `result: null`, and `error`.

```sh
.venv/bin/python -m taskmaster_eval run \
  --out /tmp/taskmaster-aquaduck-smoke --limit 1 --cases task.json \
  --baseline-results extractor-review.json --baseline-agent 'Recruiter intake v1' \
  --aquaduck-url http://127.0.0.1:3716/v1 \
  --endpoint-model "$AQD_SERVED_MODEL" --model-revision "$AQD_MODEL_REVISION" \
  --hardware "$AQD_PILOT_HARDWARE"
```

Set the model ID to the one served by Aquaduck. Record the runtime build, hardware, model revision, and quantization used. After the smoke test, prepare the [ten synthetic briefs](../pilots/recruiter-intake/cases.json) with matching extractor exports, use a new output folder, and remove `--limit`. For an authorized SIE endpoint, use `--sie-url` and provide `SIE_API_KEY` in the environment if the endpoint requires it. To compare completed files from another runtime, pass `--candidate-results` instead of an endpoint. The benchmark records endpoint failures and keeps going.

Give the recruiter `packet.json`, `reviews-template.json`, and the [buyer rubric](../skills/recruiter-intake-brief/skillfolio.json). Keep `key.json` and the full result exports with the operator. Import the standalone JSON files in `taskmaster-results/` into Taskmaster when the buyer's task IDs match. Record the first-pass decision, review minutes, correction minutes, and assignment-to-approval time. Review both drafts under the same policy. The local fixture never supplies a buyer decision.

```sh
.venv/bin/python -m taskmaster_eval buyer-metrics /tmp/taskmaster-aquaduck-cohort \
  --key path/to/key.json --reviews completed-reviews.json \
  --costs execution-costs.json --hourly-rate 60 --out buyer-comparison.json
```

Enter your actual fully loaded hourly rate. Key `execution-costs.json` by the trial ID shown in the comparison. Use `execution_cost_usd` for the delivered attempt and `earlier_run_costs_usd` for all earlier attempts, including failed runs. For a trial with no delivery, put all attempt costs in the earlier list. Use `null` for an unknown charge. A missing cost leaves cost per accepted brief unavailable. Include allocated machine time, energy, and operating costs for local runs using one consistent allocation method. The buyer comparison reports approval rates across all assignments, median time to approval, and total execution and recruiter labor cost per accepted brief. It lists pending records before calculating full-cohort metrics.

Ask Kirah to confirm the supported hardware and model for this benchmark and describe a comparable senior-care deployment. Request the workflow, deployment footprint, local and cloud routing, and a reference the operator is permitted to share.

## ClearNode budget verification

The reference ledger holds the maximum charge before dispatch, atomically checks one budget across attempts, and settles receipts against the Skillfolio task ID. A provider must honor the reserved ceiling for this pattern to enforce a real external spending limit. Pending or unknown charges keep their reservations. Each retry has a new attempt ID. Transport replays keep the original ID.

| Probe on one task with a $0.10 cap | Expected receipt or decision |
| --- | --- |
| Submit two $0.07 reservations concurrently | One reservation, one denial before dispatch |
| Request a $0.06 retry while the first reservation is pending | Denied |
| Settle the failed first request at $0.04. Retry with a $0.06 ceiling | Retry admitted within the original cap |
| Settle the retry at $0.03 and replay the reservation and receipt | One retry charge, $0.07 total tied to the task |
| Request another $0.031 reservation | Denied without dispatch |

Ask Daniels for an authorized test endpoint and itemized events that show the task ID, attempt ID, reservation, dispatch decision, and final charge. Run the same probe against ClearNode and reconcile both the receipts and any upstream provider charges. The current implementation runs the probe against SQLite with scripted amounts. Aquaduck and SIE results leave provider spend unverified until metering is supplied.

## First buyer offer

Proposed pilot terms for one healthcare staffing agency. The agency sends hiring-manager notes for up to five job orders. Skillfolio delivers a draft for each with confirmed requirements, preferences, and questions to resolve. The recruiter applies the buyer rubric. Test **$25 per accepted brief**, with a **$125 maximum** for the first batch. The $25 is an illustrative offer drawn from the fixture reward. Agree the real terms with the agency before any paid work and use an invite-only workspace for buyer notes. Time the agency's current manual process on comparable work. Ask for a second paid batch after reviewing first-pass approval, turnaround, and cost from the first one.

The pipeline follows Damien Benveniste’s separation of cases, trial evidence, and grades. It uses Pydantic Evals to score the saved trials. [Evaluation outline](https://www.theaiedge.io/p/build-an-agent-comparison-pipeline-with-pydantic) · [Pydantic Evals docs](https://pydantic.dev/docs/ai/evals/evals/)
