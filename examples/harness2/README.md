# 用 Recurva 运行 Harness²

这个示例在 WorkBuddy-Bench Office 上运行 [Harness²](https://github.com/google-research/harness2)。内层针对单个任务改进智能体的提示词、技能和脚本，外层把经验保存在同一任务类别的经验库中。入口是 `run.py`，两层的定义在 `recipe.py`。

## 离线检查

在仓库根目录执行以下命令。测试使用模拟任务和模型，无需 Docker、数据集或 API 密钥。

```bash
uv sync --locked
.venv/bin/python -m pytest -q examples/harness2/tests
```

## 运行真实任务

1. 启动 Docker，确保当前用户可以运行 `docker info`。
2. 在启动 Python 之前，设置环境变量 `H2_WORKBUDDY_ROOT`，指向 WorkBuddy-Bench 根目录。该目录下应有 `datasets/wb-bench-office-v1.0/tasks/` 和 `datasets/wb-bench-office-v1.0/shared/verifier/`。评分会加载其中的 Python 代码，请使用可信的本地副本。
3. 在仓库根目录的 `.env` 中设置 `LLM_BASE_URL`、`LLM_API_KEY` 和 `H2_MODEL`。服务需支持 OpenAI 兼容的 Chat Completions 和工具调用。运行任务和评分都会产生模型调用费用。

先在一个任务上检查模型、容器和评分能否正常工作。

```bash
export H2_WORKBUDDY_ROOT=/path/to/workbuddy-bench
.venv/bin/python -m examples.harness2.evaluate \
    --base-only --categories doc-ops --split val --limit 1 --out runs/office-smoke
```

再按 `splits.json` 中的顺序处理一个类别的 `stream` 任务。

```bash
.venv/bin/python -m examples.harness2.run --category doc-ops --out runs/office
.venv/bin/python -m recurva.report runs/office/experiment
```

运行摘要写入 `runs/office/summary.json`，快照和事件日志保存在 `runs/office/experiment/`。中断后，在原命令末尾加 `--resume`。使用 `--category all` 时，每个类别单独运行，输出位于 `<out>/<category>/`。

## 切换变体

三个入口共用任务划分和执行代码。请给每个变体指定独立的输出目录。

| 入口 | 行为 |
|---|---|
| `examples.harness2.run` | 记录当前任务的评分，选择候选和积累经验时不读取评分。 |
| `examples.harness2.plus.run --variant P1` | 增加同类别验证集 `val` 的评估，评分仍对内层方法隐藏。 |
| `examples.harness2.plus.run --variant P2` | 外层比较采纳候选和初始版本的验证分数。仅在分数提高时接纳经验。缺少可比较的分数时沿用默认接纳规则，并记录 `no_y`。 |

```bash
.venv/bin/python -m examples.harness2.plus.run --variant P1 --category doc-ops --out runs/p1
.venv/bin/python -m examples.harness2.plus.run --variant P2 --category doc-ops --out runs/p2
```

完成改进后，用独立的 `test` 任务评估采纳的候选和初始版本。下例读取默认入口的输出。可替换 `--runs` 和 `--out` 来评估其他变体。

```bash
.venv/bin/python -m examples.harness2.evaluate \
    --runs runs/office --split test --repeats 1 --out runs/office-test
```

结果写入 `runs/office-test/test_summary.json`。若此前使用 `--category all`，请将各类别子目录作为 `--runs` 的参数。

## 文件索引

| 文件 | 作用 |
|---|---|
| `run.py` | 解析任务和并发参数，启动或恢复运行，写出摘要。 |
| `recipe.py` | 定义内外两层、共享执行器、反馈 X 和封存评估 Y。 |
| `recursion.py` | 实现候选提议、合并、选择、反思和经验库。 |
| `harness.py` | 定义可编辑文件，校验内容并组装系统提示词。 |
| `prompts.py` | 保存各阶段的提示词，改编自 Google Harness² 的 `harness2/core/prompts.py`（Apache-2.0）。 |
| `agent.py` | 驱动模型会话，处理工具调用和结束条件。 |
| `llm.py` | 读取模型配置，处理请求、重试和用量。 |
| `workbuddy.py` | 加载任务，管理 Docker 沙箱，调用上游规则和模型评分器。 |
| `rollout.py` | 执行一次任务，收集交付物并请求评分。 |
| `splits.py`、`splits.json` | 生成和读取固定的任务流、验证集与测试集划分。 |
| `evaluate.py` | 从已完成的运行读取候选，支持初始版本单独评估和重复评估。 |
| `baseline.py` | 单独执行初始版本，使用 `--out` 指定输出位置。 |
| `standalone.py` | 不通过 Recurva 调度，直接执行 Harness²。使用 `--tasks` 指定逗号分隔的任务 ID，并传入 `--out`。 |
| `plus/run.py` | 选择 P1 或 P2，复用默认运行入口。 |
| `plus/variants/p1.py` | 为内层增加验证集评估。 |
| `plus/variants/p2.py` | 根据验证分数决定是否把经验写入库中。 |
| `tests/test_harness2.py` | 离线验证任务流程、候选选择、运行恢复和评估。 |
| `tests/test_harness2_plus.py` | 验证变体入口、验证集评分和经验接纳规则。 |
