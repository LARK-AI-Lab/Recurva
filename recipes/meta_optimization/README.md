# meta_optimization：元优化（两层都有独立的 X/Y）

外层优化的是**内层怎么改进**，比如搜索的超参数、提议策略、improver 的 prompt、library 等等。评估一个外层候选，就是**用它跑一次全新的内层改进过程**，看内层最终交付了什么。两层都有各自独立的 X 和 Y，所以外层的改进也是可以被验证的。

```text
LayerRun "meta"（外层：元参数）
  Step t：Method 只读外层 X → 提出一批元参数候选 → Commit
    外层 X 评估（InnerProcessQuality，训练任务）
      ├─ LayerRun "inner"（任务 a，用这个元参数）→ 内层交付结果的 Y ─┐
      ├─ LayerRun "inner"（任务 b）                                  ├→ 平均 → 外层 X → 外层 Method
      └─ ……                                                          ┘
    外层 Y 评估（同一个类，留出任务 e、f）→ 平均 → 外层 Y*（封存）
  结束：retain_best 按外层 Y 保留
```

| 要素 | 外层 | 内层 |
|---|---|---|
| target | `meta`：`{"initial_step", "decay"}` | `policy`：`{"threshold"}` |
| Method | `MetaSearch`：先网格搜索，再围绕外层 X 最好的候选细化 | `InnerSearch`：搜索行为由元参数控制，预算固定为 3 步 |
| X | 训练任务上，内层交付结果的 Y 的平均值 | 训练 case 上的准确率 |
| Y | **留出任务**上，内层交付结果的 Y 的平均值，对外层 Method 封存 | 留出 case 上的准确率，对内层 Method 封存 |
| Y 的消费者 | 开发者和外层 `retain_best` | 外层的受信任 Evaluator（通过边策略授权）和内层 `retain_best` |
| 能否声称已验证 | **能**：更好的改进过程在留出任务上得到了验证 | **能**：在留出 case 上得到了验证 |

要点：

- **外层的 X 和 Y 用的是不同的任务集**。在训练任务上表现好的元参数，在留出任务上未必好，这正是外层的 Y 要防的过拟合。
- **子层的 Y 授权给外层的 Evaluator，而不是外层的 Method**。边策略 `observe={"status","retained","y","cost"}` 让外层的受信任 Evaluator 拿到内层的 Y，再由它聚合成外层 X 的一个数；外层 Method 只能通过 `ctx.feedback.views()` 看到这个数，看不到任何具体的子 run。
- **消费子层的 Y，不会自动让它变成父层的指标。** 这里是**显式地**定义了两个外层 suite：`train_tasks` 是外层 X，`heldout_tasks` 是外层 Y。父层自己的 Y 来自它自己的留出任务。
- **成本**：每个外层候选要跑 `len(训练任务) + len(留出任务)` 次完整的内层改进过程。真实场景下一定要设置预算，例如 `Budget({"cost_usd": Limit(50)})`，也可以给每条边单独设预算（`NestingPolicy(budget=...)`）。
- 把内层换成 `test_time_adaptation`，外层的 target 换成 Harness² 的 library 或 improver prompt，就得到 `examples/harness2/plus` 的结构。

```bash
.venv/bin/python -m recipes.meta_optimization.recipe --out /tmp/meta
.venv/bin/python -m recurva.report /tmp/meta --html /tmp/meta.html
```
