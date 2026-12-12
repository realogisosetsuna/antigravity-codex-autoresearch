# Astra 协作

[返回首页](../README.md) · [六个 MCP 工具](../plugins/auto-research/README.md) · [实验与调度](experiments.md)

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
| `pending` | 保留 `job_id`，继续收获已批准的工作。同一项目的后续变化会合并处理。 |
| `ready` | 读完建议，核对证据覆盖范围，登记 `accept`、`adapt`、`reject` 或 `defer` 并写明原因。 |
| `recorded` | 已登记。暂缓的决定可补充判断，旧批次不能替新证据签核。 |
| `failed` / `uncertain` | 先查私有任务记录。确认失败的同一批次可以显式 `--retry` 一次。派单结果不明时避免重投。 |

例如已核对证据并决定部分采纳时，用实际回执 ID 和理由替换变量。

```bash
python3 scripts/research_cycle.py --project-dir "$P" \
  --job-id "$JOB" --ack adapt --reason "$WHY"
```

自动分析以目标版本、台账和评测锁内容区分批次。输入包含目标、约束、阶段、上一决定摘要与最近 **12 行**的部分字段。需要更早的对照时，用 `astra_consult` 指定允许读取的材料。不要把凭据或封存数据写入目标、台账或提示。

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
- 自动分析固定使用 GPT-6.3-Astra Ultra 和 `auto`。同一分析线程最多四轮，历史用量未知、预计用量达到有效容量的七成或目标改变时重新交接。手动 `astra_resume` 沿用原窗口，跨目标、未知线程或需要换窗时另开咨询。
- 直接使用 Codex 可选 `codex -p astra-272k`、`codex -p astra-512k`、`codex -p astra-872k`。这些配置只选择模型和窗口。`astra-ro` 是只读配置，`astra-code` 允许工作区写入与联网。详见[配置文件](../codex_profiles/)。

## 找回任务

`job_id` 用于收取一次调用，`thread_id` 用于续接同一问题。MCP 重载后，从原项目用 `astra_wait(job_id="实际任务ID", wait_sec=600)` 查询。超时或失联时先核对工作树与产物，避免重放写操作。

普通 MCP 任务默认使用 `ultra`，进程预算 2,400 秒。可通过服务进程的 `ASTRA_MODEL` 和 `ASTRA_REASONING_EFFORT` 设置手动任务默认值。可用 `background=true` 异步执行。只有具备验收测试、预算和停止条件的多步任务才考虑 `persistent`。它立即返回任务 ID，最长运行 7,200 秒。自动协作的项目级分析独立于这些手动任务。
