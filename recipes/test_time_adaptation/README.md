# Test-time adaptation

Improve a strategy on a single instance. Run the baseline, propose variants,
execute each once, and let the method choose using **execution evidence alone**.
The executor computes a score but keeps it sealed from the method. This follows
the task-level Propose–Probe–Compose loop in Harness².

```text
LayerRun "adapt" (one instance)
  Step 1    Commit [base]
  Step 2    Commit two variants using the baseline pass count
  Step 3    Select using X → outputs["adopted"] with no new candidates
  Candidate ── Execute once ┬─ X (output and trace) → method
                            └─ Y (sealed grade) → developer
  Retention    retain_none
```

| Component | In this recipe | In the Harness² inner loop |
|---|---|---|
| Target | `strategy` stores `{"passes": n}` for bubble sort. | Harness file tree. |
| Shared execution | `Solve` produces the output and grade in a single run. | The agent works in Docker and WorkBuddy grades the result. |
| X | Output list and execution trace. | Rollout trajectory and rendered deliverables. |
| Y | Sealed agreement with the correct answer. | Sealed WorkBuddy reward. |
| Selection | Count inversions in the visible output. | An LLM chooses from deliverables without seeing scores. |
| Retention | `retain_none` | `retain_none` in the original score-blind design. |
| Evidence of improvement | Limited to the current instance. | Also limited to the current instance. |

## Implementation notes

- **Share execution.** `LayerDefinition(execute=Solve())` runs each candidate once.
  Both evaluators call `await ctx.execution()` and expose different parts of the
  result. Recurva logs the sealed result and reuses it on resume.
- **Distinguish sealed scores from held-out data.** X and Y come from the same
  instance. The recipe prints the adopted name and the grades by name. Compare
  them there. The report summarizes the best Y and shows `retained=[]` because
  the method makes the choice. To test transfer, evaluate
  on separate instances as in [meta-optimization](../meta_optimization/).
- **Pass the decision to a parent.** The method writes its choice to `ctx.outputs`.
  A parent can read it through `observe={"outputs"}`. See [accumulation](../accumulation/).

```bash
.venv/bin/python -m recipes.test_time_adaptation.recipe --out /tmp/tta
.venv/bin/python -m recurva.report /tmp/tta
```
