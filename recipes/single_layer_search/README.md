# Single-layer search

Use one loop to search for a classification threshold. The method proposes
candidates using visible feedback (X). At the end of the run, `retain_best`
compares candidates on a held-out set (Y).

```text
LayerRun "search"
  Step t    Read X feedback → propose candidates → commit
  Candidate ├─ X on training cases → feedback view → method
            └─ Y on held-out cases → sealed record
  Finish    retain_best selects by Y
```

| Component | In this recipe | Adapting it to a real task |
|---|---|---|
| Target | `policy` stores `{"threshold": t}`. | Use a prompt, configuration, source file, or harness tree. |
| Method | `CoordinateSearch` halves its step size around the best threshold on X. | Supply a search algorithm, evolutionary strategy, or LLM proposer. |
| X | `train` returns accuracy and individual misclassifications. | Choose calibration data and set `feedback=` to control what the method sees. |
| Y | `heldout` returns a single sealed accuracy score. | Keep held-out cases and scores hidden from the method. |
| Who uses Y | The developer and `retain_best`. | Use the report to inspect the retention decision. |
| Evidence of improvement | Compare the candidate's held-out accuracy against the baseline. | Keep the evaluation data separate from the search. |

## Implementation notes

- When X scores tie, the earliest committed candidate wins. Evaluator latency
  cannot change which threshold the next step explores.
- Submit the starting threshold alongside the first proposals to establish a baseline on Y.
- X can include detailed feedback. The method reads `ctx.feedback.views()` and has no Y score in that view.
- If calibration accuracy rises while held-out accuracy stalls, check for overfitting. Compare `x:train:accuracy` and `y:heldout:accuracy` in the HTML report.
- `state()` and `load_state()` preserve the search step size across interruptions. Pass `resume=True` to continue.

```bash
.venv/bin/python -m recipes.single_layer_search.recipe --out /tmp/sls
.venv/bin/python -m recurva.report /tmp/sls --html /tmp/sls.html
```
