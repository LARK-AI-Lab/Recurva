# Harness² on Recurva（Harvey Legal Agent Benchmark）

> [!IMPORTANT]
> **此示例尚缺少外部任务代码，单独克隆 Recurva 无法完成在线运行和离线评分。**
> 当前仓库未包含 `gear_tasks.harvey`，`uv sync --extra harvey` 也不会安装它。
> 运行前还需准备 Harvey LAB 源码和任务数据，默认配置还会加载原版 Harness² 源码。
> 请先核对[外部依赖清单](#外部依赖和历史运行)。缺少相应依赖时，部分集成测试会跳过，Recurva 核心包仍可独立使用。

本目录在 Recurva（`recurva`）上运行 **Harvey LAB（Legal Agent Benchmark）** 的 score-blind 两层递归 Harness²（`k=1`）实验，包含单臂运行、24 领域固定 100 题配对对照（`base` vs `h2-rear-k1`）、运行监控、故障副本恢复与离线 Kimi-K3 评分汇总。

## 架构概览

1. **两层 Recurva 编排（`team_experiment.py`）**
   - **外层 `harvey-stream`**：在单个法律领域内按固定题序串行推进，将上一题更新后的状态与同领域经验库（`head`）传给下一题。
   - **内层 `harvey-task`**：
     - `base` 臂：每题 1 个 Step（`reference`），始终使用初始 `H0`。
     - `h2-rear-k1` 臂：每题最多 3 个 Step：`base`（`reference`）→ 并行 `invariant` / `domain` 分支（各自 `propose + probe`）→ `aggregate`（`compose → final → reflect`）。
   - 在线运行全程 score-blind（`y={}`、`retention=retain_none`，`online/planner.py` 通过 `no_scores` 阻止任何分数/rubric 字段进入在线状态），完成后写出 `sealed.json`。

2. **执行器与沙箱（`lab_executor.py` + `lab_worker.py`）**
   - 每个 stage 由 `LabExecutor` 启动隔离子进程 `lab_worker.py`，在 **Podman 容器**中运行外部固定版本的 Harvey LAB 原生 Agent（可编辑表面为 `system_prompt.md` 与 `skills/**`）。
   - 容器/worker 不直接访问模型网关，而是通过 `stdin`/`stdout` JSON 管道将 `messages + tools` 发回宿主机，经 Recurva 的 `await ctx.chat(..., model=role)` 统一调度、记账并写入 `events.jsonl`（支持 `solver` 与 `improver` 分角色配置模型）。

3. **离线评分与汇总（`grade_pilot.py` + `offline_judge_worker.py` + `aggregate_test100.py`）**
   - 领域封存后离线加载 `sealed.json` 中的答卷文件，调用独立的 LAB judge（如 Kimi-K3）逐条评审，并计算 Partial、All-Pass、配对差值与 bootstrap 区间。

## 目录结构

```text
examples/harvey/
├── README.md                  # 本说明
├── TEST100.md                 # 固定 100 题实验记录与运维/恢复手册
├── online/                    # 在线状态机、数据视图、反馈校验与证据协议
│   ├── planner.py             # score-blind k=1 阶段规划与状态转移
│   ├── protocol.py            # 证据文件组装、反思经验解析、执行校验
│   ├── data.py                # 公开 actor 任务视图加载与摘要校验
│   └── feedback.py            # 阶段反馈与 harness 合法性校验
├── team_experiment.py         # HarveyExperiment（Recurva 外层/内层 LayerDefinition）
├── lab_executor.py            # LabExecutor：桥接 LAB Podman worker 与 Recurva ctx.chat
├── lab_worker.py              # 隔离子进程：在原 LAB 环境中运行 actor_sync
├── author_prompts.py          # Harness² 论文提议/合并/反思 prompt 模板
├── author_trajectory.py       # 轨迹渲染与 compact 字节预算裁剪
├── pilot_provider.py          # 绑定账本的 OpenAIProvider 适配器
├── key_provider.py            # 多 Key 轮换、限流退避与恢复配额 Provider
├── strict_stream_provider.py  # 严格流式独立 usage 帧校验 Provider
├── run_pilot.py               # 单臂 dev pilot 入口（含 runtime source_hashes）
├── run_with_key.py            # 使用 provider quota 跑单臂（支持断点续跑）
├── run_with_strict_stream.py  # 启用严格流式校验的单臂入口
├── prepare_test100.py         # 生成 24 领域 100 题清单与 spec
├── run_test100.py             # 24 领域 Base/H2 配对协调器
├── grade_pilot.py / offline_judge_worker.py / offline_outputs.py # 离线评分链路
├── harness_audit.py / transfer_audit.py / test100_telemetry.py   # 审计与遥测
└── pilot_report.py / aggregate_test100.py                        # 统计报告生成
```

## 常用命令

在仓库根目录执行（需 `uv sync --extra harvey`）：

```bash
# 1. 运行单个 Harvey dev arm
.venv/bin/python -m examples.harvey.run_pilot \
  --project <project-root> \
  --spec <arm.spec.json> \
  --run <run-dir>

# 2. 运行 24 领域固定 100 题配对实验（全部封存后默认自动触发离线评分，写入 <run-root>/graded）
.venv/bin/python -m examples.harvey.run_test100 \
  --project <project-root> \
  --specs <run-root>/specs \
  --out <run-root> \
  --primary-env <primary.env> \
  --second-env <second.env>

# 3. 生成总报告（默认读取 <run-root>/specs 与 <run-root>/graded；如目录独立，可显式传 --specs / --grades）
.venv/bin/python -m examples.harvey.aggregate_test100 \
  --project <project-root> \
  --run <run-root> \
  --output <report-dir>

# 可选：若第 2 步传了 --skip-grade，或仅对部分已封存领域单独离线评分
.venv/bin/python -m examples.harvey.grade_pilot \
  --project <project-root> \
  --specs <specs-dir> \
  --output <grade-out> \
  --provider-quota \
  --grade-selected \
  --cohort <area>=<run-root>/<area>
```

> 运行记录与流式用量校验说明见 [TEST100.md](TEST100.md)。

## 回归测试

本地不依赖容器与网络的 Harvey 回归测试：

```bash
.venv/bin/python -m pytest -q examples/harvey/tests
```

### 外部依赖和历史运行

`uv sync --extra harvey` 安装的是 Python 辅助依赖。完整的在线运行和离线评分还需要本仓库之外的代码与数据。

| 位置 | 内容与用途 |
|---|---|
| `<project>/downstreams/tasks/src/gear_tasks/harvey/` | 外部任务包。`budget.py` 负责用量记账，`online/backend.py` 校验源码清单，`online/worker.py` 提供执行和评分入口。源码校验还会读取 `online/vm_transport.py` 与 `online/protocol.py`。 |
| 规格文件中的 `backend.lab_root` | 固定版本的 Harvey LAB 源码，提供 `harness.adapters.base` 和评估材料。执行任务还需配置 Podman。 |
| 规格文件中的 `author_root` 和 `author_inventory` | `run_with_key.py` 的非 `legacy` 模式需要原版 Harness² 源码与校验清单，以加载 `harness2/substrate/opencode.py`。 |
| `<project>/.runtime/harvey-harness2-data-20261112-001/` | 任务数据。 |
| `<project>/downstreams/tasks/docs/harvey-harness2/` | 任务划分文件 `split.lock.json` 和测试顺序 `stream-orders.json`。 |

用 `--project` 指定上表的 `<project>`。集成测试读取 `RECURVA_HARVEY_TASK_PACKAGE`、`RECURVA_HARVEY_LAB_SOURCE` 和 `RECURVA_HARVEY_AUTHOR_SPEC`。汇总测试从测试文件的父目录向上查找 `downstreams/tasks/docs/harvey-harness2/stream-orders.json`。

新运行把事件日志和快照写入运行目录下的 `recurva/`。已有运行若仅含旧的 `gear/`，读取和恢复时沿用原目录。轨迹格式标识保持不变，以便校验历史记录。
