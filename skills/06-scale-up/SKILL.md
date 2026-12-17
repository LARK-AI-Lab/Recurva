---
name: 06-scale-up
description: Use when preparing a paid Recurva run, configuring limits or resuming after interruption.
---

# Scale up

The algorithm works at toy scale. What changes now is that runs last for days,
cost money, and fail in the middle.

## Budgets and concurrency

Set [budgets](../../docs/source_en/guides/budgets.md) from the pilot. Limit
both spend and calls. Add a parent `child_runs` limit for nested designs.
For example, pass this budget to the root `LayerDefinition` after calibrating it.

```python
from recurva import Budget, Limit

budget = Budget({"cost_usd": Limit(200), "model_calls": Limit(50_000), "child_runs": Limit(100)})
```

`eval_concurrency` limits (candidate, role) groups per run. Suites in one
group may run together. Limit shared endpoints and container pools separately.

## Providers

Supply the real USD prices per million input and output tokens for each
provider. Here `rates` and `backup_rates` are mappings with `input_tokens`
and `output_tokens` keys. Use model IDs supported by the respective endpoints.

```python
from recurva import Experiment, OpenAIProvider, load_dotenv

load_dotenv()
models = {
    "default": OpenAIProvider.from_env(model_id, price=rates),
    "judge": OpenAIProvider.from_env(judge_id, prefix="BACKUP_", price=backup_rates),
}
exp = Experiment(root, models=models)
exp.on_shutdown(cleanup)
```

The judge uses `BACKUP_LLM_*` only when explicitly selected. Verify
`cost_usd` and token counts in pilot `usage` events. Inspect `attempts` and
`retry_wait_s` there and `retried` in the text report. Check the
[provider guide](../../docs/source_en/guides/models.md) for streaming
requirements. Under a hard `cost_usd` limit the built-in provider needs
both rates before dispatch. Charges arrive after a response, so in-flight
requests can exceed the limit. Reconcile missing usage with the endpoint
before retrying. Report-time `--price` cannot enforce a budget.

## Interrupt and resume

Test [resume](../../docs/source_en/guides/resume.md) early in the real run.
Use `exp.interrupt()` across platforms. On supported POSIX main loops
`SIGINT` or `SIGTERM` also works. Recreate the providers and shutdown hooks
as above, then use `await exp.run(layer, resume=True)` with the original
parameters. Finished children, including failed ones, are reused when the
call repeats. Check committed outputs and cumulative subtree costs.

## Operational record

Record decisions in `<experiment-directory>/NOTES.md` as you go.

- which commit the run started from, and whether both arms share it
- the model, endpoint and any mid-run switch
- every rerun, with the reason — infrastructure failure or a real retry
- the rule for distinguishing a verified service outage from a task timeout

Decide that rule before the first failure, or you will decide it in a way that
favours your hypothesis.

## Watching a run

```bash
python -m recurva.report runs/tune
python -m recurva.tensorboard runs/tune --follow
```

Use a dedicated export directory as described in
[Observability](../../docs/source_en/guides/observability.md).
Track `usage_subtree_cumulative/*` at the root for total spending.
`usage_cumulative/*` covers only the current run.

## Gate

A hard budget on every runaway dimension; you have resumed the real run at
least once deliberately and confirmed finished work was reused; the
operational rules are written down before you need them.
