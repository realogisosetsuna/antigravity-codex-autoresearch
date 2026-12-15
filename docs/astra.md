# Astra 协作

[返回首页](../README.md) · [六个 MCP 工具](../plugins/auto-research/README.md) · [实验与调度](experiments.md)

## 无人值守权限

在可信的本机安装中，可将 `config/autonomy.local.json` 设为 `{"full_access":true}`。只有系统仓库的本机配置能启用此选项。该文件不入库，项目目标、台账和提示都不能授权。省略配置时，自动分析只启用证据服务器，编码默认限制在工作区。

启用后，该安装下的新分析、设计、质疑、咨询、代码评审和实现任务以当前系统用户权限运行，使用 `danger-full-access`、`approval_policy="never"` 与实时搜索。内置证据服务器单独设为自动批准。可直接执行 Shell、读写文件、使用网络及检索本地资料。工作树只隔离改动，无法限制进程访问其他目录。请仅在可信环境启用，尤其要防范检索内容中的恶意指令。外部服务的登录和配额仍然适用。禁用时将开关改为 `false`，下一次新任务生效。

研究分工仍适用。核查时只在临时文件中计算，主控负责训练、合并和实验登记。保留盲测边界与设备归属。两份正式独立匿名终审只读冻结快照。显式 `enable_network=false` 的实现和 `writable=false` 的续聊仍按调用者的限制执行。旧会话不能自动提权。

## 读一次分析，记一次判断

在项目根目录启动 Antigravity。主控调用 `astra_cycle` 可以同时看到当前分析和调度状态。外部终端也能从系统仓库根目录查询。

```bash
P="$PWD/projects/demo"
python3 scripts/research_cycle.py --project-dir "$P"
```

| `status` | 处理方式 |
| --- | --- |
| `inactive` / `closed` | 核对目标是否激活、绑定、暂停或已结题，以及 `codex_collaboration` 开关。 |
| `new` | 如需分析，传 `submit=true`，终端使用 `--submit`。这会消耗模型额度。 |
| `batching` | 台账最后变更后等 60 秒，最长从首条起等 180 秒。无需重复提交。 |
| `pending` | 保留 `job_id`，继续收获已批准的工作。同一项目的后续变化会合并处理。 |
| `ready` | 读完建议，核对证据覆盖范围，登记 `accept`、`adapt`、`reject` 或 `defer` 并写明原因。 |
| `recorded` | 已登记。暂缓的决定可补充判断，旧批次不能替新证据签核。 |
| `failed` / `uncertain` | 先查私有任务记录。确认失败的同一批次可以显式 `--retry` 一次。派单结果不明时避免重投。 |

例如已核对证据并决定部分采纳时，用实际回执 ID 和理由替换变量。

```bash
python3 scripts/research_cycle.py --project-dir "$P" \
  --job-id "$JOB" --ack adapt --reason "$WHY"
```

`access` 报告实际启动策略、各类工具完成和失败次数及已识别的审批拒绝。`coverage` 只统计命中，不代表结论正确。`batch` 报告新增行和该轮可获得的 token 用量。`context_report.py` 汇总合并的额外行、缓存及检索命中。

自动分析以目标版本、台账和评测锁内容区分批次。自动带入最近 12 条与最多 10 条历史候选，ID 前缀只用于召回。分析、设计和质疑可以自主检索整个台账的实验字段、搜索报告、分页读配置与原始 JSON 数值。`compare_metrics` 一次可对照多份 JSON 的同名指标。`evidence.read_count` 汇总各路检索的成功返回，`hits=0` 表示未命中。超过 20 条时主控收到摘要，完整记录留在本机。按材料估算 24–112 次查询和约 60–960 KB 的返回预算。全权限下超出估算仅提示一次，仍可继续读取。受限模式按预算停止。独立终审继续隔离。

数据来自本次快照中的 `RESEARCH_PLAN.md`、目标的 `evidence_files` 和登记时哈希匹配的材料。旧对照可在不入库的 `config/evidence.local.json` 中按项目绝对路径列出 `[{"exp_id":"...","file":"runs/.../summary.json","sha256":"..."}]`。只登记可共享、非封存材料。文件变化时跳过，检查 `unavailable`。工具不能接收任意路径。

分析首句给出证据支持的最强主张。逐项判断是否能定稿，区分直接对照、交互及泛化范围。反例和不确定性要量化，只有会改变判断的缺口才阻止该项结论收敛。不要把凭据或封存数据写入目标、台账或提示。

通常由结果登记和 Stop 检查触发分析。若还有外部程序直接改写台账，可在已绑定且活跃的项目执行 `python3 scripts/watch_results.py --project-dir "$P" --install` 安装用户级 systemd 路径监听。停用时用 `systemctl --user disable --now "$UNIT"`，`UNIT` 为安装时输出的 `.path` 单元名。

## 选择窗口和档位

先预览需要共同读取的证据量。此命令不发起模型请求。

```bash
python3 scripts/context_report.py --project-dir "$P" --joint --evidence-tokens 200000
```

例如，三份材料必须同时对照时，可在 `astra_consult` 的参数中加入下面的预算。只估计提示正文之外的材料，避免重复计数。

```json
{
  "context_profile": "auto",
  "context_budget": {
    "evidence": {"papers": 60000, "code": 40000, "results": 100000},
    "requires_joint_context": true
  }
}
```

- 普通 MCP 任务的窗口优先级为单次 `context_profile`、[本机配置](../config/context.example.json)中的项目绝对路径、`default`、`auto`。配置文件保存为 `config/context.local.json`。可选 `standard`、`extended`、`inherit` 或 `auto`。
- `auto` 读取本机模型缓存。按 272K / 872K 和 95% 有效比例计算，标准有效容量为 258,400。估算超过 180,880 且证据必须共同读取时，选择扩展窗口。能拆分时优先拆分。缓存缺失时继承 CLI 设置。检查 `requested_window`、`observed_effective` 和 `verification`，预览值只是估计。
- 自动分析固定使用 GPT-6.3-Astra Ultra 和 `auto`。同一问题可连续复用线程。目标、活动主张、协议、队列阶段或版本变化时交接；上下文已压缩、窗口不符、历史用量未知或预计占用达到有效容量七成也交接。新线程带入近期决策，重新核对证据。自动估算考虑相关报告、对照与检索开销。目标的 `analysis_joint_files` 可额外选入已授权材料的相对路径参与估算，不增加读取权限。`session` 区分预计窗口与实测窗口。手动 `astra_resume` 沿用原窗口，跨目标、未知线程或需要换窗时另开咨询。
- 直接使用 Codex 可选 `codex -p astra-272k`、`codex -p astra-512k`、`codex -p astra-872k`。这些配置只选择模型和窗口。`astra-ro` 是只读配置，`astra-code` 允许工作区写入与联网。详见[配置文件](../codex_profiles/)。

## 找回任务

`job_id` 用于收取一次调用，`thread_id` 用于续接同一问题。MCP 重载后，从原项目用 `astra_wait(job_id="实际任务ID", wait_sec=600)` 查询。超时或失联时先核对工作树与产物，避免重放写操作。

系统只使用 `ultra` 和 `persistent` 两档。初审、复审和常规咨询默认使用 `ultra`，进程预算 2,400 秒。旧调用或 `ASTRA_REASONING_EFFORT` 设置的较低档位会提升到 `ultra`。可用 `background=true` 异步执行。具备验收测试、预算和停止条件的多步任务可选择 `persistent`，立即返回任务 ID，最长运行 7,200 秒。该设置仅作用于 Auto Research 调用的 Astra。

## 上卡前审查

长跑和跨节点训练前由 Carbon 指定实际命令、配置、数据边界和已有测试。每个独立实验用一个固定的 `review_id`。同一轮修复即使换了提交也沿用原 ID。省略时，同一主控项目、工作目录、目标版本和绑定会话共享一个默认 ID。

```text
astra_review(cwd="/path/to/project", review_id="wave-1", base_branch="main",
             focus_prompt="计划运行 train.py --config wave1.yaml，核对 KL 梯度、训练集隔离和单卡绑定。已有测试见 reports/wave1.txt")
```

| 返回结果 | 主控如何处理 |
| --- | --- |
| `NO_BLOCKERS` | 当前检查范围内没有阻塞项。核对独立的数据锁、资源授权和启动前提后结束审查。 |
| `BLOCKED` | 核对实际触发条件、代码位置、证据和影响。修复后用最小回归测试验证。缺少校准产物时，生成并核对产物即可。 |
| `INCOMPLETE` | 缺少关键证据或没有成功查阅记录。补齐具体检查。失败、超时或仅有中间输出也不能视为通过。 |

只在本地测试无法解决关键疑问时复审一次，沿用原 ID，并在 `changes` 中附修复差异和测试证据。复审只带入阻塞项与关键缺口。未解决的问题由主控实测关闭，或暂停受影响的实验。重复请求不会重新派单，旧回执不能授权新代码。

```text
astra_review(cwd="/path/to/project", review_id="wave-1", commit_sha="修复提交",
             focus_prompt="沿用 wave1.yaml", changes="恢复条件 KL 的梯度项，有限差分已通过，需核对第二子步是否重复计入")
```

只对计划运行中可达的风险要求整改。例如默认输出目录确实指向冻结数据时应阻止写入。假设有人另造软链接或篡改计数器的情形只记为建议。不要为清空 `notes` 修改代码、重跑全套测试或更换 ID 追求签字。涉及共享行为、广泛影响或明确要求时保留全套测试。

论文公式核对单独用 `purpose="alignment"`。正式双审与证据完整性要求见[证据与结项](evidence.md)。

## 配对统计与实现

已评测的逐项 JSON 可在本机证据清单中逐文件登记。在已有的实验 ID、文件和 SHA256 之外，填写方法名 `arm`、训练种子整数 `seed`、协议标签 `protocol`。JSON 以划分名为键，值为包含 `id` 和数值指标的对象列表。只登记允许用于本阶段的打分结果。协议标签须由登记者核实。工具仅向模型提供字段目录与汇总值。

`paired_statistics` 接受 `arms="A,B"` 或 `"A,B,C,D"`，另传 `split` 和 `metric`。结果为 A−B 或 (A−B)−(C−D)，原始单位、样本等权。要求同协议、同种子集合、同一样本及匹配的参考长度。按样本共同重采样 2,000 次得到条件区间，单列各训练种子的效应。区间不涵盖新种子的不确定性，未做多重比较校正。不能用它替代语料级加权统计。

设计阶段同时给出实现、CPU 测试及统计分析计划。已保留候选需要改代码时，主控传 `astra_cycle(implement="候选 ID", token="当前令牌")`。该操作启动一次独立 Git 工作树任务，使用 Persistent，默认隐藏 GPU，联网按本机无人值守设置。用 `astra_wait` 收取，审查差异后再决定是否合入。收获既有队列时不开放此入口。
