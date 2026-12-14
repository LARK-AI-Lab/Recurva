# test_time_adaptation：测试时适配

**在同一个实例上**反复改进：先跑一次 base，提出变体，各跑一次，再由 Method **只凭执行证据**选出要采纳的候选。分数在执行时就计算出来，但对 Method 封存。这正是 Harness² 内层（单任务 PPC）的骨架。

```text
LayerRun "adapt"（一个实例）
  Step 1：Commit [base]
  Step 2：Commit [变体1, 变体2]            （依据 base 的执行证据）
  Step 3：只看 X 证据选出采纳的候选 → outputs["adopted"]，不再提交
  每个候选：Executor 执行一次 ─┬→ X：输出、轨迹（没有分数）→ Method
                              └→ Y：评分（封存）→ 开发者
  retention：retain_none（分数不参与任何选择）
```

| 要素 | 本 recipe | Harness² 内层 |
|---|---|---|
| target | `strategy`：`{"passes": n}` | harness 文件树 |
| 共享执行 | `Solve`：对实例执行一次，同时得到输出和评分 | agent 在 docker 里做任务，再由 WorkBuddy 评分 |
| X | 输出列表和执行轨迹 | rollout 轨迹和渲染后的交付物 |
| Y | 输出和正确答案的吻合度，封存 | WorkBuddy reward，封存 |
| Method 怎么选 | 数输出里的逆序对（只用可见证据） | LLM 只看交付物做盲选 |
| retention | `retain_none` | 同左（原版不用分数做任何决策） |
| 能否声称已验证 | **只能说明这个实例上变好了**，不能说明能泛化 | 同左 |

要点：

- **"一次执行、两路披露"**：`LayerDefinition(execute=Solve())` 让每个候选只执行一次。X 和 Y 的 Evaluator 都通过 `await ctx.execution()` 读取同一份结果，各自只披露自己的部分。执行结果会封存记入日志，所以恢复时不需要重新执行。
- **Y 不是留出数据**：它和 X 来自同一个实例，只是对 Method 封存而已。它可以回答"Method 的选择和 oracle 是否一致"（开发者在报告里对比 `adopted` 和各候选的 Y），但不能回答"这个改进能不能迁移到别的实例"。要回答后者，就要在外层用 `meta_optimization` 这类模式，在留出实例上评估。
- Method 的选择写在 `ctx.outputs` 里。外层可以通过边策略 `observe={"outputs"}` 拿到它（见 `accumulation`）。

```bash
.venv/bin/python -m recipes.test_time_adaptation.recipe --out /tmp/tta
.venv/bin/python -m recurva.report /tmp/tta
```
