# Recruiter intake pilot

The pilot asks whether a faster draft also gets recruiter approval sooner. Use the same [ten fictional briefs](cases.json) for Skillfolio's existing extractor, the proposed HarnessRouter configurations, and an optional Superlinked SIE configuration. Use the [skill instructions](../../skills/recruiter-intake-brief/SKILL.md) and [buyer rubric](../../skills/recruiter-intake-brief/skillfolio.json) for each configuration. Record the agent version, model version, prompt or guide version, and environment before running the set.

1. Preserve the task ID when assigning each brief. In the private preview, use the actual task ID from the buyer's exported record when importing a result.
2. Track every run, including retries and failures. Export delivered work in the [result format](../../skills/recruiter-intake-brief/examples/result.json). Report `null` when execution cost or elapsed time is unavailable.
3. Give reviewers each brief and rubric with its drafts in randomized order. Mask the configuration, model, and execution telemetry. Keep the mapping between review labels and configurations until all reviews are recorded.
4. Record the buyer's final decision, whether the first delivered draft qualified without correction, and staff review and correction time. Time to approval starts when the task is assigned and ends when the recruiter accepts it. Apply the same deadline and review policy to each configuration.
5. Restore the configuration mapping and run the comparison for the complete matched set. These public fixtures are for a small feasibility test. Reserve new cases for later evaluation of a tuned model.

## Comparison records

See [example-reviews.json](example-reviews.json) for a runnable fictional comparison. Provide one row per configuration and task. Put each earlier attempt's cost, including failed attempts, in `earlier_run_costs_usd`. The final delivery's execution cost comes from `result.cost_usd`. If nothing was delivered, set `result` to `null` and record all attempts in the cost list. Use `null` for an unrecorded attempt cost. An empty list means there were no earlier attempts.

A review has a final `decision` of `accepted`, `rejected`, or `no_delivery`, a boolean `first_pass_accepted`, and numeric `review_minutes` and `correction_minutes`. Enter `time_to_approval_seconds` for accepted work and `null` otherwise. Use the same fully loaded hourly rate for review and edits across configurations.

- **First-pass acceptance** is the number of drafts accepted without correction divided by all assigned tasks, including tasks that produced no delivery.
- **Median time to approval** summarizes accepted briefs. Runtime is available separately in each result.
- **Total cost per accepted brief** adds execution costs for all attempts and all review and correction labor, then divides by accepted briefs. The metric is unavailable if any execution cost is missing or if no briefs are accepted. The posted buyer reward and execution cost are different measures.

The toolkit computes metrics from completed records. The live HarnessRouter comparison and a paid buyer trial are proposed.

## Run with Superlinked SIE

Use the [SIE chat completions endpoint](https://superlinked.com/models/qwen-qwen3-5-4b) on a deployment you control or have permission to use. The command defaults to `Qwen/Qwen3.5-4B`. Pass the actual endpoint as `--base-url` and set `SIE_API_KEY` in the process environment if the endpoint requires authentication. The command sends the skill and hiring-manager notes to that endpoint. Use the fictional briefs for this pilot.

```sh
python3 skillfolio.py run-sie skills/recruiter-intake-brief/examples/task.json \
  --base-url "$SIE_BASE_URL" --model-revision "$SIE_MODEL_REVISION" > sie-result.json

python3 skillfolio.py run-sie pilots/recruiter-intake/cases.json \
  --base-url "$SIE_BASE_URL" --model-revision "$SIE_MODEL_REVISION" > sie-attempts.json
```

Set `SIE_BASE_URL` and `SIE_MODEL_REVISION` for the selected deployment. The revision is supplied by the operator. Omit `--model-revision` if the deployment cannot confirm it. Use `--model` to select another supported generation model.

The first command emits an importable v1 result for the sample task. The cohort command emits one record per task with the task ID, result, and any error. If a request fails, the command keeps the other records, exits with a nonzero status, and makes no automatic retries. For buyer review, export each successful `result` object on its own. Capture each failed attempt when recording the review cohort.

The runner measures elapsed time for the SIE call and leaves `cost_usd` as `null`. Fill in reconciled execution costs when invoices or GPU accounting are available. The buyer's decision, review time, and correction time go in the comparison record. The benchmark requires a configured endpoint and actual recruiter reviews.
