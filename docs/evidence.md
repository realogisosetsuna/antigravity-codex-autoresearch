# 证据与结项

[返回首页](../README.md) · [实验台账](experiments.md) · [论文工作流程](../plugins/auto-research/skills/paper-orchestra/SKILL.md)

结项要求取自项目的 `RESEARCH_GOAL.json`。开始前核对 `required_files`、`min_experiments`、`min_full_good_experiments` 与 `quality_gates`。[新项目模板](../templates/RESEARCH_GOAL.json)默认关闭四项可选检查。启用后，主控必须提供与当前目标和证据一致的报告。

## 锁定评测协议

以下以示例项目为例。在系统仓库根目录执行，先替换为已核实且允许读取的脚本和清单。`lock` 会写入或更新锁。已有锁时先用 `verify` 检查差异，避免覆盖原始记录。

```bash
P="$PWD/projects/demo"
python3 scripts/lock_eval_protocol.py lock --project-dir "$P" \
  --files scripts/eval.py configs/dev_split.json
python3 scripts/lock_eval_protocol.py verify --project-dir "$P" --require-present
```

`require_eval_lock_verify` 要求锁已激活、包含文件且哈希一致。不要把封存数据列入锁、送审材料或自动审计的文件列表。

## 归因与评审

通过 Antigravity 的 `run_workflow` 调用下列工作流，参数中的 `project_dir` 使用实际项目绝对路径。实验 ID 要在当前目标版本登记，并用 `--evidence-file` 绑定可核查的产物。

**[配对归因](../workflows/ablation_attribution_critic.py)** 接收 `claims` 数组。以下是一项主张的示例。每对按对照、处理的顺序填写。

```json
{
  "claim": "固定预算下加入 A 降低 WER",
  "factor": "A",
  "direction": "lower",
  "minimum": 0.01,
  "pairs": [["base_42", "a_42"], ["base_43", "a_43"]]
}
```

登记每个实验时指定 `--seed` 和 `--evidence-file runs/controls/实验ID.json`。文件包含 `exp_id`、`primary_metric`（如 `wer=0.23`）、`metric`、数值 `value`、`dataset`、`order`、`budget`、`seed`、`evaluator`、`decoding` 和 `factors` 字典。配对中只能改变指定因素，跨对使用不同种子。

程序按 `higher` 或 `lower` 统一改善方向，至少两个种子才计算配对差值的 95% t 区间。区间下界达到 `minimum` 才判为 `supports`，上界小于等于 `-minimum` 时为 `harms`，其余为 `uncertain`。缺对照、预算混杂或区间不足时保留不确定性。`require_ablation_attribution` 要求 `runs/ablation_attribution_report.json` 中所有主张都获得支持。交互效应需分别检查另一因素开启和关闭的情况。

**[独立评审](../workflows/peer_review_rebuttal_loop.py)** 接收 `manuscript`、`experiments` 和 `round_idx`。选择 `paper/` 或 `docs/` 下可发送给模型的非空 Markdown 或 LaTeX 稿件，以及关键实验 ID 数组。

第一轮用 `round_idx=1` 开启两个独立的只读 Astra 线程，分别检查方法和泛化。完成后再次调用同一轮收取报告。第二轮须先完成第一轮并修改证据，沿用原问题 ID。每个目标版本最多两轮。`require_peer_review` 会从原始回执重新计算均分，默认门槛为 7.5，只有均分达标且无未关闭的关键问题才能得到 `outcome=sufficient`。不要直接修改 `runs/peer_review_report.json` 或据此自动投递训练。

## 审计与签核

```bash
python3 scripts/integrity_audit.py --project-dir "$P"
python3 scripts/project_doctor.py --project-dir "$P"
```

启用 `require_integrity_audit` 后，检查 `runs/integrity_audit_report.json` 的 `passed`、`coverage` 和 `missing`。默认检查台账、评测协议、稿件引用和方法映射。默认发现范围包括 `paper/**/*.tex` 和 `docs/*.md`，可用 `--manuscript` 指定稿件。

| 额外要求 | 如何取得相应证据 |
| --- | --- |
| `require_reproduction` | 在目标的 `reproduction_metrics` 数组中登记 `file`、`key`、`expected`、`atol`，用 `--repro-cmd` 执行已核准的复现命令。 |
| `require_online` | 仅在登录节点用 `--online` 联网核对文献。默认最多查 40 项，用 `--max-online` 调整。未覆盖项需单独处理。 |
| `require_alignment` | 主控核对论文与实现，写入 `runs/method_code_alignment.json`。审计可用 `--require-alignment-file` 检查映射记录和行号。 |

先处理 `concerns`，确认队列已收齐、结论写入报告、最新分析已登记，再将 `completed` 设为 `true` 并复查 `candidate_ready`。稿件、台账或目标改变后检查报告是否过期。工作树曾有未提交修改时，须另存准确的代码与运行记录，避免只凭一个 Git 提交号宣称可复现。若缺少证据，记录缺口，避免重复训练或重新揭盲。

## 离线回放历史决定

[decision_replay.py](../scripts/decision_replay.py) 只记录本地比较，不调用模型。使用 `python3 scripts/decision_replay.py 操作 案例代号 输入.json`，按 `freeze → answer → rate → report` 执行。

冻结时提供 `objective`、`constraints`、整数 `cutoff`、`observations`（含 `at`、`control`、`measurement`）、`reference` 和 `rubric`。程序只保留截止时刻及以前的观测，先人工移除泄露后续结论的文字。仅将盲包交给答题者。答案含 `arm`、`choice`、`reason`，选项为 `continue`、`discriminate`、`switch`、`stop` 或 `narrow`。评分人只看匿名答案，以 `id`、`rater` 和 `checks` 中的全部 `MEASURES` 布尔项记录评分。至少两人评分后，按 `id` 查看分歧。
