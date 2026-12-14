# accumulation：沿任务流积累经验

两层结构：**外层沿着同一领域的任务流积累一个 library**；对每个任务，外层的受信任 Evaluator 启动一次内层，内层在这个实例上做测试时适配（见 `test_time_adaptation`），参考 library 作为起点，结束时写出一条新经验。外层把经验并入 library，再用于下一个任务。这正是 Harness² 外层（harnessing-level recursion）的骨架。

```text
LayerRun "stream"（外层，没有 Y）
  Step t：并入前面各任务的经验 → Commit [用于任务 t 的 library]
          X 评估（Episode，trusted-evaluation）
            └─ LayerRun "task"（内层：任务 t 上的测试时适配）
                 library 作为只读 target（mutation boundary 保证）
                 结束：outputs = {采纳的候选, 经验}
          外层通过 observe={"status","outputs","cost"} 拿到内层的产出
```

| 要素 | 外层 | 内层 |
|---|---|---|
| target | `library`：`{"lessons": [...]}` | `strategy`，加上只读的 `library` |
| Method | `Accumulate`：只追加、不筛选 | `AdaptWithLibrary`：参考 library 定起点 → 变体 → 只看证据采纳 → 写出经验 |
| X | 内层的产出（采纳的候选、经验） | 执行证据（输出） |
| Y | **无** | 同一实例的评分，封存 |
| 边策略 | — | `observe={"status","outputs","cost"}`：外层看不到内层的 Y |
| 能否声称已验证 | **不能**（unverified） | 只能说明这个实例上变好了 |

要点：

- **外层不是一个"优化循环"**。它每一步只有一个候选（当前的 library），不在多个候选之间比较，也没有指标来证明 library 让内层改进得更好。这是 Harness² 原版的设计，也是它的局限。
- **library 是参考材料，不是答案**。内层要自己决定是否采用其中的经验，并在当前实例上重新验证，对应 Harness² 里"复制到 harness 并重新核实事实"的要求。
- 要让外层成为真正的优化层，需要外层有自己的候选比较和**留出评估**，见 `meta_optimization`。

```bash
.venv/bin/python -m recipes.accumulation.recipe --out /tmp/acc
.venv/bin/python -m recurva.report /tmp/acc
```
