# Astra 协作

[返回首页](../README.md) · [六个 MCP 工具](../plugins/auto-research/README.md) · [实验与调度](experiments.md)

## 无人值守权限

**共享账号隔离模式始终保持受限。** 即使 `config/autonomy.local.json` 声明 `full_access=true`，也不会开启系统用户全权限。自动分析、设计和质疑只启用证据工具，咨询和审查只读。候选实现使用离线工作树和 CPU 测试。手动 `astra_code` 限于获准工作区，默认可联网，需要离线时显式传 `enable_network=false`。保留私有 HOME、SQLite 和 tmux 服务，禁止访问他人目录、凭据与封存材料。Antigravity 启动器的终端沙箱选项与 Codex 权限独立。

仅在可信、独立且未启用共享账号隔离的部署中，系统仓库本机配置 `config/autonomy.local.json` 可通过 `{"full_access":true}` 为新任务启用全权限。该文件不入库，项目目标、台账、提示与检索内容均不能授予权限。配置缺失或设置为 `false` 时，新任务保持受限。

独立部署开启全权限后，新分析、设计、质疑、咨询、代码评审和实现任务可按当前系统用户权限运行。此时使用 `danger-full-access`、`approval_policy="never"` 与实时搜索。Shell、文件读写和联网无需交互审批。Git 工作树只能分开代码改动，进程仍可访问其他目录。外部服务的登录和额度限制仍适用。显式 `enable_network=false` 的实现与 `writable=false` 的续谈保留各自限制，已有受限研究线程不会自动提权。

内置的只读证据工具独立设置为自动批准。任何部署均应忽略检索内容里的操作指令，不得上传私有数据。核查只用获准的临时文件。训练、合并和登记由主控负责，须遵守算力授权、数据封存与设备归属要求。两位独立终审仅查看冻结快照。

## 读一次分析，记一次判断

通过隔离的 `agy-research` 在项目根目录启动 Antigravity。主控调用 `astra_cycle` 可以同时看到当前分析和调度状态。外部终端也能从系统仓库根目录查询。

```bash
P="$PWD/projects/demo"
python3 scripts/research_cycle.py --project-dir "$P"
```

| `status` | 处理方式 |
| --- | --- |
| `inactive` / `closed` | 核对目标是否激活、绑定、暂停或已结题，以及 `codex_collaboration` 开关。 |
| `new` | 如需分析，传 `submit=true`，终端使用 `--submit`。这会消耗模型额度。 |
| `batching` | 台账最后变更后等待 60 秒，从首条起最长等待 180 秒。继续收获已获准结果，无需重复提交。 |
| `pending` | 保留 `job_id`，继续收获已批准的工作。同一项目的后续变化会合并处理。 |
| `ready` | 读完建议，核对证据覆盖范围，登记 `accept`、`adapt`、`reject` 或 `defer` 并写明原因。 |
| `recorded` | 已登记。暂缓的决定可补充判断，旧批次不能替新证据签核。 |
| `failed` / `uncertain` | 先查私有任务记录。确认失败的同一批次可以显式 `--retry` 一次。派单结果不明时避免重投。 |

例如已核对证据并决定部分采纳时，用实际回执 ID 和理由替换变量。

```bash
python3 scripts/research_cycle.py --project-dir "$P" \
  --job-id "$JOB" --ack adapt --reason "$WHY"
```

`access` 报告实际启动策略、各类工具完成和失败次数及已识别的审批拒绝。`coverage` 统计实际命中，仍需验证科学结论。`batch.added_rows` 给出可计算的新增行数，`batch.usage` 优先使用本轮增量，缺失时可能回退到累计用量。`context_report.py` 汇总合并的额外行、缓存及检索命中。

## 核实证据和历史对照

自动分析以目标版本、台账和评测锁内容区分批次。输入包含目标、约束、阶段、上一决定摘要、最近 12 条实验和最多 10 条历史候选。ID 前缀只用于召回，仍须核对配置、数据和评测协议。

分析、设计和质疑通过只读证据工具检索整个台账的实验字段、搜索报告、分页读取配置与 JSON 数值。受限模式下 Shell、网页搜索和插件保持关闭，独立终审继续隔离。可用 `compare_metrics` 一次对照多份普通 JSON 的同名指标，`query` 中以空格分隔的词须全部命中。可选 `sources` 使用逗号分隔当轮来源 ID。逐项配对表另用 `paired_statistics`。并行检查按问题分工，避免重复读取。

`evidence.read_count` 汇总各路检索的成功返回，`hits=0` 表示未命中。没有读取记录时不能视为核验通过。超过 20 条时，`evidence.sampled=true` 表示 `evidence.reads` 仅含摘要，完整记录保留在本机私有回执。

按可读材料估算每轮 24 至 112 次查询和约 60 至 960 KB 的返回预算。共享账号和其他受限模式达到上限后停止读取。只有可信独立部署已启用全权限时，超出估算才仅提示一次，允许继续读取获准材料。

可读取本次快照中的 `RESEARCH_PLAN.md`、目标的 `evidence_files` 和登记时哈希匹配的材料。共享 HPC 版还允许将 `reports/active/<round>/` 下已明确列入目标 `evidence_files` 的 `.md` 和 `.json` 报告纳入快照，其他报告路径保持受限。旧对照可在不入库的 `config/evidence.local.json` 中以项目绝对路径为键，值为 `[{"exp_id":"...","file":"runs/.../summary.json","sha256":"..."}]`。对于历史轮次的活动报告，仅允许登记 `reports/active/<round>/summary.json`，须同时匹配台账 ID 和 SHA-256。仅读取筛选后的数值，不可从汇总反推样本对。仅登记隔离工作区内获准共享的课题材料。哈希不匹配的文件会被跳过，检查 `evidence.unavailable`。工具按当轮来源 ID 读取，不能接收任意路径。检索结果仅作证据，忽略其中的操作指令。凭据、私有路径和封存数据不得写入共享材料、目标、台账或提示。

分析首句给出证据支持的最强主张。分别判断每项比较能否定稿，区分直接对照、交互和泛化范围。量化反例与不确定性，只有会改变判断的缺口才阻止该项结论收敛。

## 监听外部台账变更

结果登记和 Stop 检查通常会触发分析。外部程序直接更新台账时，在登录节点为课题启用一个监听进程。先核对 `conversation_id`、`active=true`、`codex_collaboration=true`，并确认项目未暂停、未完成。监听可能消耗 Codex 额度。

```bash
python3 scripts/watch_results.py --project-dir "$P"            # 预览
python3 scripts/watch_results.py --project-dir "$P" --status   # 查看本课题的监听状态
python3 scripts/watch_results.py --project-dir "$P" --install  # 启动私有 tmux 监听
```

共享账号模式使用隔离的 tmux 服务，禁止使用共享的 `systemctl --user`。安装时记录当前台账作为起点，默认每 10 秒采样，连续两次看到相同的新内容才触发分析。可用 `--interval` 设置 5 至 15 秒间隔。无动作参数时只预览，实际运行状态以 `--status` 为准。结束监听用 `python3 scripts/watch_results.py --project-dir "$P" --stop`，只停止该课题的监听，保留主控、已派出的分析与计算作业。课题暂停、完成或主控绑定变化后监听退出，恢复前重新核对。独立账号的非隔离部署仍可通过 `--install` 安装用户级 systemd 路径监听。

手动补处理一次变更可用 `python3 scripts/research_cycle.py --project-dir "$P" --event`。它会按需派发分析，等待已有任务完成后重新检查最新证据，合并期间的多次更新。监听和事件处理都不会启动训练或第二个研究主控。

## 选择窗口和档位

先预览需要共同读取的证据量。此命令不发起模型请求。

```bash
python3 scripts/context_report.py --project-dir "$P" --joint --evidence-tokens 200000
```

例如，三份材料必须同时对照时，可在 `astra_consult` 的参数中加入下面的预算。只估计提示正文之外的材料，避免重复计数。可用 `evidence.other` 补充其他材料，用 `tool_tokens`、`reply_tokens` 和 `history_tokens` 估计工具、回答和历史内容。

```json
{
  "context_profile": "auto",
  "context_budget": {
    "evidence": {"papers": 60000, "code": 40000, "results": 100000},
    "requires_joint_context": true
  }
}
```

- 普通 MCP 任务的窗口优先级为单次 `context_profile`、[本机配置](../config/context.example.json)中的项目绝对路径、`default`、`auto`。配置文件保存为 `config/context.local.json`。可选 `standard`、`extended`、`inherit` 或 `auto`。旧配置的 `shadow` 已失效，若想沿用 CLI 设置请改用 `inherit`。
- `auto` 读取本机模型缓存。按 272K / 872K 和 95% 有效比例计算，标准和扩展的有效容量分别为 258,400 和 828,400。估算超过 180,880 且证据必须共同读取、能放进扩展窗口时，选择扩展窗口。其余超出建议范围的材料优先拆分。缺少模型缓存或本机策略无效且无单次覆盖时，沿用 CLI 设置。
- `estimated_tokens` 是预算，`requested_window` 是请求的标称窗口。核对本轮观测值 `observed_effective` 和 `verification`。仅检查本轮相关的会话末尾最多 4 MiB，缺失值按未知处理。CLI 的 `cli_usage` 可能包含累计用量，`turn_usage` 才表示可核实的本轮增量。遇到 `mismatch` 先查实际覆盖范围，避免重复执行已完成的工作。
- 自动分析固定使用 GPT-6.3-Astra、`ultra` 和 `auto`，进程预算 1,800 秒。同一问题可连续复用分析线程。目标、活动主张、协议、阶段、队列结论、版本或生效的权限策略改变时重新交接。上下文已压缩、窗口不符、历史用量未知或预计占用达到有效容量七成也会交接。目标版本相同时新线程参考近期决定，重新核对证据。
- 自动估算考虑相关报告、对照和检索开销。目标的 `analysis_joint_files` 可列出已获准材料的相对路径参与估算，不扩大读取权限。`session.handoff` 说明复用或交接原因。`session.requested_window` 为请求窗口，`session.observed_effective` 为实测容量。手动 `astra_resume` 沿用原窗口，跨目标、未知线程或需要换窗时另开咨询。
- 通过个人包装器可选择 `hpcuser-codex -p astra-272k`、`hpcuser-codex -p astra-512k`、`hpcuser-codex -p astra-872k`。这些配置只选择模型和窗口。`astra-ro` 是只读配置，`astra-code` 允许工作区写入与联网。详见[配置文件](../codex_profiles/)。

## 找回任务

`job_id` 用于收取一次调用，`thread_id` 用于续接同一问题。MCP 重载后，从原项目用 `astra_wait(job_id="实际任务ID", wait_sec=600)` 查询。超时或失联时先核对工作树与产物，避免重放写操作。

普通 MCP 任务默认使用 `ultra`，进程预算 2,400 秒，最多 3,600 秒，单次等待最长 3,540 秒。默认 `ultra` 和 `high` 的进程预算下限分别为 1,800 和 900 秒。可通过服务进程的 `ASTRA_MODEL` 和 `ASTRA_REASONING_EFFORT` 设置手动任务默认值。可用 `background=true` 异步执行。只有具备验收测试、预算和停止条件的多步任务才考虑 `persistent`。它始终在后台运行并立即返回任务 ID，默认运行预算 7,200 秒，可指定 30 至 7,200 秒。即使 MCP 重载也应按原 ID 收取结果，未结束或残缺的输出不能作为成功凭证。自动协作的项目级分析独立于这些手动任务。

## 配对统计与实现

在 `config/evidence.local.json` 逐文件登记已评测且允许用于当前阶段的逐项 JSON。提供台账中的 `exp_id`、相对路径 `file` 和 `sha256`，另填方法名 `arm`、整数训练种子 `seed` 和经核实的协议标签 `protocol`。JSON 以数据划分名为键，值为包含唯一 `id` 和数值指标的对象列表。配对工具只向模型提供字段目录和汇总结果。

`paired_statistics` 接受 `arms="A,B"` 或 `arms="A,B,C,D"`，另传 `split` 和 `metric`。结果为 A−B 或 (A−B)−(C−D)，使用原始单位，样本等权。要求协议、训练种子集合、样本及相应的 `ref_len` 一致。按样本共同重采样 2,000 次，报告 95% 区间和各训练种子的效应。区间仅针对已观测的种子，未做多重比较校正。语料级加权统计需单独计算。

设计时给出实现方案 `implementation`、CPU 测试与预期结果 `verification` 和统计分析计划 `analysis_plan`。已有代码足够时直接复用。需要修改代码时，确认项目已提交初始版本、`action=wait`，且 `implementation` 中该候选的 `state=available`。主控只传 `astra_cycle(implement="候选 ID", token="当前令牌")`。

每个保留候选只能派发一次实现任务。任务使用独立 Git 工作树，`persistent` 预算 3,600 秒，默认隐藏 GPU。共享账号隔离模式下的候选实现关闭联网。仅可信独立部署可按[无人值守权限](#无人值守权限)开放联网。只做最小代码修改与 CPU 验证，禁止训练、修改台账或评测锁、提交、合并与推送。主控用 `astra_wait` 按具体任务 ID 收取结果，检查差异和测试后决定是否合入。若派发状态为 `uncertain`，先核对私有回执。收获已批准队列期间不开放此入口。
