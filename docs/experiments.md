# 实验与调度

[返回首页](../README.md) · [分析回执](astra.md) · [证据与结项](evidence.md)

在系统仓库根目录执行命令。把 `demo` 换成项目名。新项目先写好 [RESEARCH_PLAN.md](../templates/RESEARCH_PLAN.md)，再按[目标模板](../templates/RESEARCH_GOAL.json)绑定主会话。研究目标、硬约束或验收标准改变时递增 `goal_version`，保留旧版本的失败记录与已用预算。当前统一采用 `enforce` 调度策略。请由绑定的主控维护台账、提交作业并整合代码。

## 读懂下一步

```bash
P="$PWD/projects/demo"
python3 scripts/hypothesis_ctl.py next-wave --project-dir "$P"
```

查看 `action`、`budget`、`winners` 和 `token`。`next-wave` 只查询。修改调度状态要使用刚返回的 `token`，每次写入或证据变化后重新查询。

| `action` | 主控下一步 |
| --- | --- |
| `closed` | 检查是否尚未激活、暂停或已完成，不派新任务。 |
| `harvest` | 优先收获已批准的队列，核实剩余任务并写入结论。 |
| `wait` | 查看 `pending`，处理已保留的实验、补验证、修复或基础设施故障。 |
| `consult` | 读取 `astra_cycle`，按[协作流程](astra.md)登记判断。`defer` 会继续等待决定。 |
| `propose` / `challenge` | 用 `generate` 请求方案或独立质疑。保留返回的任务 ID。 |
| `collect` | 用 `collect` 收取同一任务。仍在运行时等待下一检查点。 |
| `reserve` | 核实对照、预测、最小实效、成本与放弃条件。只能保留排在首位的合格候选。 |
| `stop` | 停止发起探索，整理证据和结论。结项需另行核验。 |

两个[探索工作流](../workflows/) `evolutionary_discovery_wave.py` 与 `dual_hypothesis_tournament.py` 调用同一调度器。通过 Antigravity 的 `run_workflow` 传入 `project_dir`。默认可以请求模型或收取设计，传 `"generate": false` 可只预览。

## 登记一次实验

先复现基线，核对数据划分和评测命令。确认协议后，用 `lock_eval_protocol.py lock` 记录允许检查的脚本和清单。下面是**示例数据**，只在真实产物就绪后用实际 ID、数值和路径登记。

```bash
python3 scripts/log_experiment.py --project-dir "$P" \
  --exp-id base_42 --tier baseline_full --seed 42 \
  --hypothesis "固定预算下的基线" --config "steps=1000" \
  --metric "wer=0.23" --guardrails "rtf=0.40" --decision baseline \
  --notes "democluster-a:temp/gpu08 job=$SLURM_ID 8xA800" \
  --evidence-file runs/controls/base_42.json
```

- 在 `--notes` 记录实际集群、分区、节点、作业 ID 和卡数。另一集群记作 `democluster-i:ai/<node>`。作业 ID 按集群区分，投递和撤单遵守[集群流程](../plugins/auto-research/skills/auto-research/references/cluster_gpu_storage.md)。
- 一个实验 ID 对应一行。不得用同一 ID 改写结果。可用 `--run-id` 标明执行尝试，`--gpu-hours` 登记成本，重复 `--evidence-file` 绑定多份证据。需要单独验证的种子和重跑请分别使用新实验 ID，避免多个执行回执导致归属不明。
- 调度出的试验须用 `--parent-id` 指向候选，`--tier` 与候选的 `subset` 或 `full` 一致。`--decision` 记录单次结果。跨实验的科学判断另用 `verdict` 提交。
- 有效台账变更可触发批次分析，可能消耗 Codex 额度。用 `python3 scripts/log_experiment.py --project-dir "$P" --summary` 查看统计。历史标签的计数不能替代当前版本调度器返回的 `winners`。

## 提交决定

设计任务围绕一次决策比较继续、做判别实验、换方向或停止，最多提出四个备选方案。候选按预计 GPU 小时、复杂度和 ID 排序。只在 `reserve` 时运行以下命令。把 `TOKEN` 设为刚查询的令牌，将 `h1` 换成首个候选 ID。保留候选不会分配显卡。

```bash
python3 scripts/hypothesis_ctl.py reserve --project-dir "$P" \
  --token "$TOKEN" --data '{"id":"h1"}'
```

同一命令格式也适用于其他操作。`generate` 和 `collect` 无需 `--data`，其余操作传 JSON。

| 操作 | 所需数据 |
| --- | --- |
| `implement` | `id` 必须是本轮已保留且未派发实现任务的候选。只做实现与 CPU 验证，详见 [Astra 协作](astra.md#配对统计与实现)。 |
| `verdict` | `id`、`reason` 和 `verdict`。`infra`、`engineer`、`validation`、`abandon` 分别表示故障、修复、待验证和放弃。 |
| 有结果的 `verdict` | `negative`、`inconclusive`、`advance`、`confirmed` 还要传 `results`，列出本轮未使用过的实验 ID。 |
| `confirmed` 的额外条件 | 至少两个不同种子的 `full` 结果均为 `good` 或 `keep`，与当前目标下的 `baseline_full` 或 `full` 对照可比，评测锁未变。`comparison` 填 `data`、`metric`、`stage`、`control`、`matched`、`guardrails_pass`、`effect`。主控核实配置和护栏，`matched` 与 `guardrails_pass` 均须为真，改善幅度为正且达到 `min_effect`。 |
| `finish-queue` | `outstanding` 为 0 并给出 `reason`。先人工核实任务已收齐，把结论写入 `evidence_files` 中列出的全部报告，并对当批分析登记 `accept`、`adapt` 或 `reject`。 |
| `close` | 提供 `reason` 结束探索。先处理未收任务。 |

每个目标版本上限为四轮探索、两次工程修复。`discovery_gpu_hours` 可限制候选的预计总成本。连续两次 `negative` 或 `inconclusive` 会触发独立质疑，在剩余预算内最多再做一次判别实验。不能用改名、重复结果或历史 `keep` 补足胜者数。

## 实验血缘

登记前用 `--parent-id` 指定准确的已有实验或假设 ID。没有父项时保留默认值。未知父项和循环会被拒绝。

同一配置的重评若误写了父 ID，可在写入进程空闲且目标未完成时预览修复。用 `CHILD` 表示重评实验，`PARENT` 表示正确的历史实验。错误父 ID 和正确父 ID 的实验编号必须一致。

```bash
python3 scripts/repair_lineage.py --project-dir "$P" \
  --exp-id "$CHILD" --parent-id "$PARENT"
```

核对 13 列台账、唯一的历史配置、当前目标下的执行记录和全部已登记产物的哈希。确认后将预览的 `token` 保存为 `TOKEN`，在相同命令后追加 `--apply "$TOKEN"`。修复同步更新台账和私有执行记录中的父 ID，保留原始备份与变更摘要，指标保持不变。输入变化后重新预览。台账监听已开启时，改动可能触发新一批分析。
