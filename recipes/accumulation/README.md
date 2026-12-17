# Accumulating experience across tasks

The outer loop maintains a library of lessons for one domain. For each task,
its trusted evaluator runs an inner [test-time adaptation](../test_time_adaptation/)
loop. The inner method consults the library, adapts to the current instance, and
writes a lesson. After the child succeeds, the outer method adds that lesson
to the library for the next task. This mirrors harnessing-level recursion in Harness².

```text
LayerRun "stream" (outer, no Y)
  Step t    Merge previous lessons → commit the library for task t
    X evaluator (Episode, trusted-evaluation)
      └─ LayerRun "task" (inner, test-time adaptation)
           Read the library as a target protected by a mutation boundary
           Return the adopted candidate and lesson in outputs
    Parent observes status, outputs, and cost
  Finalize   Save all lessons, including the last one, in outputs["library"]
```

| Component | Outer layer | Inner layer |
|---|---|---|
| Target | `library` stores `{"lessons": [...]}`. | `strategy` and a read-only `library`. |
| Method | `Accumulate` appends each lesson without filtering. | `AdaptWithLibrary` picks a starting point, tries variants, selects from visible evidence, and writes a lesson. |
| X | The child's adopted candidate and lesson. | Execution evidence from the output. |
| Y | None. | A sealed grade on the same instance. |
| Nesting policy | `observe={"status","outputs","cost"}` | Child Y stays hidden from the parent. |
| Evidence of improvement | Library effectiveness remains unverified. | Limited to the current instance. |

## Implementation notes

- The outer loop submits one candidate per step, the current library. It has
  no alternatives to compare and no measure of whether the library improves
  the inner loop. The original Harness² design has the same limitation.
- The first task starts with one pass. Later tasks average all prior
  `passes_per_item` values and scale the mean by the new input length.
  The method tries one extra pass and a larger increase, then selects by
  inversion count with fewer passes breaking ties.
- A failed or budget-exhausted child stops the stream. Its outputs cannot
  contribute a lesson, even if it wrote them before failing.
- To optimize the library, compare alternative candidates and give the outer
  layer its own held-out evaluation. See [meta-optimization](../meta_optimization/).

```bash
.venv/bin/python -m recipes.accumulation.recipe --out /tmp/acc
.venv/bin/python -m recurva.report /tmp/acc
```
