# Recipes：用 Recurva 设计递归自进化算法的常用模式

`recipes/` 收录的是**与具体 benchmark 无关的算法模式**。每个 recipe 聚焦一个设计选择，说明适用条件、实现技巧和需要避免的错误。最小模板可以直接运行：用确定性的玩具任务代替真实 benchmark，配一份说明，讲清楚这个模式下：

- 每一层优化什么（target），由谁提出候选（Method）；
- 每一层的 **X**（可见的校准反馈）和 **Y**（对本层封存的留出评估）分别是什么；
- **Y 由谁来消费**；
- 在什么条件下可以声称"已验证的改进"。

`examples/` 则是绑定真实 benchmark 的完整实验，例如 `examples/harness2`（Harness² 在 WorkBuddy-Bench Office 上的复现）。一个 example 通常是几个 recipe 的组合。

```bash
# 运行任意一个 recipe（几秒，无需模型和 docker）
.venv/bin/python -m recipes.single_layer_search.recipe --out /tmp/r1
.venv/bin/python -m recurva.report /tmp/r1
```

## 1. 先回答一个设计问题：有 X/Y 的层，是否一定需要一个更外的层？

**不需要。** X 和 Y 的消费者不同：

- **X** 是给本层 Method 用的反馈，本层自己就能消费。
- **Y** 是对本层 Method 封存的评估。它需要一个**本层之外的消费者**，但这个消费者不一定是另一个 layer：

| Y 的消费者 | 场景 | 在 Recurva 中怎么写 |
|---|---|---|
| **开发者**和实验级别的 retention | 最外层（相当于一个隐式的"第 0 层"，但它不是 LayerRun） | 在本层定义里配置 `y=`、`objective_y=`、`retention=`；开发者在报告和日志里看到 Y |
| **父层的受信任 Evaluator** | 父层用"子层在某批任务上达到的 Y"来评估父层自己的候选 | 子层所在的边配置 `NestingPolicy(observe={..., "y"})`，父层 Evaluator 通过 `ctx.children.run(...)` 拿到 |
| **边界上的保留策略** | 父层 Method 不能看到 Y，但需要据此保留子层候选 | 子层的 `retention=` 使用 Y；父层通过 `observe={"retained"}` 只拿到结果 |

**父层消费子层的 Y，并不会让它变成父层自己的 X 或 Y。** 父层要声称"更好的改进过程"是已验证的，必须有**自己的、对父层 Method 封存的 Y**，通常是"在留出任务上跑一次子层改进过程的效果"。`meta_optimization` 这个 recipe 就是这种写法。

### X 和 Y 的结构：指标和反馈是并列的两部分

```text
X / Y suite（Evaluator）─→ EvaluationRecord
                              ├─ metrics       指标向量（Metrics X / Metrics Y），可以为空
                              ├─ cases         逐 case 结果
                              ├─ diagnostics   诊断：轨迹、渲染后的输出、理由……
                              └─ artifacts     产物（快照）
  X：feedback 策略把整份记录投影成 Feedback View ─→ Method（ctx.feedback.views()）
  Y：整份记录封存 ─→ 开发者 / retention / 获得授权的父层 Evaluator
objective_x / objective_y：可选，把 metrics 归约成一个值，用于观察和 retention
```

- **"有 X"不等于"有 X 分数"。** 一个 X suite 可以只提供反馈（轨迹、交付物），`metrics` 为空或只放过程统计，而且不设 `objective_x`。Harness² 的内层就是这样：Method 完全依靠反馈做判断。
- **`objective_x` / `objective_y` 不是必需的。** 只有当你需要把指标向量归约成一个值时才设置，比如要画目标曲线，或者 retention 要按它比较。例外是：设了 Y suite 就必须设 `objective_y`，因为 retention 需要用它来比较候选。

## 2. 模式一览

| recipe | 层数 | X | Y | Y 的消费者 | 能否声称已验证 |
|---|---|---|---|---|---|
| [`single_layer_search`](single_layer_search/) | 1 | 训练 case 上的分数和逐 case 反馈 | 留出 case 上的分数 | 开发者和 `retain_best` | **能**：Y 是留出数据 |
| [`test_time_adaptation`](test_time_adaptation/) | 1 | 同一实例上的执行证据（输出、轨迹），**不含分数** | 同一实例的评分，封存 | 开发者作为 oracle；`retain_none` | 只能说明在这个实例上变好了，**不能**说明泛化 |
| [`accumulation`](accumulation/) | 2 | 外层：内层的产出（经验、采纳的结果） | 外层不设 Y | — | 外层**不能**（unverified） |
| [`meta_optimization`](meta_optimization/) | 2 | 外层：候选元参数下，内层在**训练任务**上达到的 Y（边策略授权） | 外层：同一候选在**留出任务**上的内层效果，对外层 Method 封存 | 开发者和外层 `retain_best` | **能**：可以验证"更好的改进过程" |

Harness² 的原版设计 = `test_time_adaptation`（内层） + `accumulation`（外层），见 `examples/harness2`。把外层换成 `meta_optimization`，就得到两层都有独立 X/Y 的设计，这是 `examples/harness2/plus` 的方向。

## 3. 怎么选

1. **你的改进需要证明能泛化吗？** 需要，就必须有留出的 Y：用 `single_layer_search`，或者在外层用 `meta_optimization`。只关心单个实例能不能做好，用 `test_time_adaptation`。
2. **外层是在"优化"还是在"积累"？** 外层如果要在多个候选之间比较，并且要证明哪个更好，用 `meta_optimization`；如果只是把内层的产出沉淀下来、供后续使用，用 `accumulation`，并接受外层的结果属于 unverified。
3. **一次执行能同时产生 X 和 Y 吗？** 比如 agent 的一次 rollout 既有轨迹又能评分，就用 `LayerDefinition(execute=...)` 共享这次执行（`test_time_adaptation` 有示范），避免重复执行。
4. **分数应不应该参与选择？** 算法如果要求完全不看分数（比如 Harness² 只靠 LLM 判断），把 retention 设为 `retain_none`：Y 照常计算并封存，但不会据此保留候选。

## 4. 指标与曲线

所有指标都来自事件日志，可以导出到 TensorBoard 查看（需要可选依赖 `recurva[tensorboard]`，开发环境的 bootstrap 已经装好）：

```bash
.venv/bin/python -m recurva.tensorboard /tmp/r1            # 一次性导出
.venv/bin/python -m recurva.tensorboard /tmp/r1 --follow   # 运行中持续追加
.venv/bin/tensorboard --logdir /tmp/r1/tensorboard
```

**布局**：`L` 是层级 id，最内层为 0，越往外越大。每个 LayerRun 是 TensorBoard 里的一个 run，目录是 `layer_L/<run_id>_<label>`；所有 tag 也都以 `layer_L/` 开头，所以界面里的曲线按层分组，同一层的多个 run 共享 tag，可以叠在一起对比。横轴统一是 step。

```text
layer_1/domain-1/                      外层的一个 LayerRun
layer_0/task-2_t1/                     内层的 LayerRun（每个任务一个）
  layer_0/metrics_x/<suite>/<metric>/<候选名>   每个候选一条曲线
  layer_0/metrics_x/<suite>/<metric>/main       主候选的曲线
  layer_0/metrics_y/...                         同上（封存，开发者视角）
  layer_0/objective_x/<候选名>|main、objective_y/...
  layer_0/basics/step_seconds|candidates|input_tokens|output_tokens|cost_usd|model_calls|child_runs|evaluations
  layer_0/usage_cumulative/<dim>
  layer_0/custom/<name>、layer_0/custom_sealed/<name>
```

**一个 step 里有多个候选时**：每个候选按名字各画一条曲线。所以**候选名要在各个 step 之间保持稳定**，用角色名（如 `inv1`、`lower`、`upper`），不要用取值（取值放进 `metadata`）。不命名时，默认名是它在这次 commit 中的位置，`c0`、`c1`……

**主候选（main）**：`Candidate(..., main=True)` 标出这一步的主候选，它的指标会在 `main` 下再写一份，连成一条主曲线。只有一个候选的 commit，默认它就是 main；一次 commit 最多只能有一个 main。

**基本指标（自动记录，不需要写任何代码）**

| tag（都在 `layer_L/` 下） | 内容 |
|---|---|
| `metrics_x/<suite>/<metric>/<候选名>`、`.../main` | Metrics X |
| `metrics_y/<suite>/<metric>/<候选名>`、`.../main` | Metrics Y（封存，开发者视角） |
| `objective_x/...`、`objective_y/...` | 本层的目标值（配置了 objective 才有） |
| `basics/step_seconds` | 每个 step 的耗时 |
| `basics/candidates` | 每个 step 提交的候选数 |
| `basics/input_tokens`、`output_tokens`、`cost_usd`、`model_calls` | 每个 step 的 token 和成本（包括这一步候选的评估开销） |
| `basics/child_runs` | 每个 step 触发内层 run 的次数 |
| `basics/evaluations` | 每个 step 的评估次数 |
| `usage_cumulative/*` | 累计 token 和成本，运行中实时更新 |

**DIY 指标**：在 Method 或 Evaluator 里调用 `ctx.metric(name, value)`。

```python
ctx.metric("search/step_size", self.step_size)        # 横轴默认是当前 step
ctx.metric("harness/inv1/always_on_chars", n)          # 名字里的 "/" 用来分组
```

- 在 Method 里，`step` 默认是当前 step；在 Evaluator 里，默认是被评估候选所在的 step。也可以显式传入 `step=...`。
- 导出到 `layer_L/custom/<name>`；在 Y 的 Evaluator 里写入的指标会自动标记为封存，导出到 `layer_L/custom_sealed/<name>`。
- 每个 recipe 都有一个 DIY 指标的例子；`examples/harness2` 记录了 harness 规模、improver 的通过率和轮数、盲选结果、library 规模等指标。

快速查看也可以不用 TensorBoard：`python -m recurva.report <exp> --csv metrics.csv --html report.html`。

## 5. 每个 recipe 的约定

- `recipe.py` 提供 `definitions(...) -> LayerDefinition`，以及一个 `main()`（`--out` 参数）。
- `recipes/tests/test_recipes.py` 会跑完四个 recipe，并断言各自的模式性质（例如 `test_time_adaptation` 必须 `retained=[]`、`accumulation` 外层必须没有 Y）。改 runtime 时它会先替你发现 recipe 坏掉。
- 玩具任务都是确定性的，不依赖模型和 docker。要换成真实任务，替换 Evaluator 和 Method 里标注了 `# 替换` 的部分即可。
- 运行结束后用 `python -m recurva.report <out>` 观察 run 树和用量（Y 以 `*` 标出，开发者视角），用 `python -m recurva.tensorboard <out>` 看曲线。
