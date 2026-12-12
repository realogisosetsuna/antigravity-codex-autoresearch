# Astra 协作

[返回首页](../README.md) · [六个 MCP 工具](../plugins/auto-research/README.md) · [实验与调度](experiments.md)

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
| `pending` | 保留 `job_id`，继续收获已批准的工作。同一项目的后续变化会合并处理。 |
| `ready` | 读完建议，核对证据覆盖范围，登记 `accept`、`adapt`、`reject` 或 `defer` 并写明原因。 |
| `recorded` | 已登记。暂缓的决定可补充判断，旧批次不能替新证据签核。 |
| `failed` / `uncertain` | 先查私有任务记录。确认失败的同一批次可以显式 `--retry` 一次。派单结果不明时避免重投。 |

例如已核对证据并决定部分采纳时，用实际回执 ID 和理由替换变量。

```bash
python3 scripts/research_cycle.py --project-dir "$P" \
  --job-id "$JOB" --ack adapt --reason "$WHY"
```

自动分析以目标版本、台账和评测锁内容区分批次。分析任务以只读模式运行，关闭 Shell、网页搜索和插件。输入包含目标、约束、阶段、上一决定摘要与最近 **12 行**的实验 ID、假设、配置、主指标和护栏指标。备注、判定标签和原始文件不会自动附上。需要更早的对照时，用 `astra_consult` 指定允许读取的材料。不要把凭据或封存数据写入目标、台账或提示。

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
- 自动分析固定使用 GPT-6.3-Astra、`ultra` 和 `auto`，进程预算 1,800 秒。同一分析线程最多四轮，历史用量未知、预计用量达到有效容量的七成或目标改变时重新交接。手动 `astra_resume` 沿用原窗口，跨目标、未知线程或需要换窗时另开咨询。
- 通过个人包装器可选择 `hpcuser-codex -p astra-272k`、`hpcuser-codex -p astra-512k`、`hpcuser-codex -p astra-872k`。这些配置只选择模型和窗口。`astra-ro` 是只读配置，`astra-code` 允许工作区写入与联网。详见[配置文件](../codex_profiles/)。

## 找回任务

`job_id` 用于收取一次调用，`thread_id` 用于续接同一问题。MCP 重载后，从原项目用 `astra_wait(job_id="实际任务ID", wait_sec=600)` 查询。超时或失联时先核对工作树与产物，避免重放写操作。

普通 MCP 任务默认使用 `ultra`，进程预算 2,400 秒，最多 3,600 秒，单次等待最长 3,540 秒。默认 `ultra` 和 `high` 的进程预算下限分别为 1,800 和 900 秒。可通过服务进程的 `ASTRA_MODEL` 和 `ASTRA_REASONING_EFFORT` 设置手动任务默认值。可用 `background=true` 异步执行。只有具备验收测试、预算和停止条件的多步任务才考虑 `persistent`。它始终在后台运行并立即返回任务 ID，默认运行预算 7,200 秒，可指定 30 至 7,200 秒。即使 MCP 重载也应按原 ID 收取结果，未结束或残缺的输出不能作为成功凭证。自动协作的项目级分析独立于这些手动任务。
