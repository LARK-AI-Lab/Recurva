# single_layer_search：单层搜索

最基本的 RSI 积木：**一层**，Method 根据 X 反馈不断提出候选，Y 在留出数据上验证，最后按 Y 保留。

```text
LayerRun "search"
  Step t：Method 读 X 反馈 → 提出一批候选 → Commit
          每个候选：X 评估（训练 case）→ Feedback View 回到 Method
                    Y 评估（留出 case，封存）
  结束：retain_best 按 Y 选出最好的候选（只对开发者可见）
```

| 要素 | 本 recipe | 换成真实任务时 |
|---|---|---|
| target | `policy`：`{"threshold": t}` | prompt、配置、代码、harness 文件树…… |
| Method | `CoordinateSearch`：围绕 X 最好的候选搜索，步长减半 | 任意搜索 / 进化 / LLM 提议算法 |
| X | `train`：训练 case 上的准确率，外加逐个分错 case 的反馈 | 可以给 Method 看的校准集，反馈的粒度由 `feedback=` 策略决定 |
| Y | `heldout`：留出 case 上的准确率，只有一个数，封存 | 不能泄露给 Method 的留出集 |
| Y 的消费者 | 开发者，以及 `retain_best` | 同左 |
| 能否声称已验证 | **能**：候选在留出数据上的 Y 优于基线 | 需要 Y 真的是留出数据 |

要点：

- **第 1 步把 base 也一起提交**，这样 Y 上就有了基线，retention 才能判断"有没有真的变好"。
- **X 可以很详细**（逐 case 反馈），**Y 只给一个数**，而且 Method 根本看不到它。Method 能用的只有 `ctx.feedback.views()`。
- 如果 X 不断上升而 Y 不升，就是对校准集过拟合。在报告里对比 `x:train:accuracy` 和 `y:heldout:accuracy` 两条曲线，就能看出来。
- Method 实现了 `state()` / `load_state()`，所以中断后可以用 `resume=True` 接着跑。

```bash
.venv/bin/python -m recipes.single_layer_search.recipe --out /tmp/sls
.venv/bin/python -m recurva.report /tmp/sls --html /tmp/sls.html
```
