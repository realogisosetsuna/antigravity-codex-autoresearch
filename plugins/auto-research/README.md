# Auto Research & Astra Bridge

[插件清单与版本](plugin.json) · [主控规则](rules/AGENTS.md)

在 `login01` 用 `agy-research -P <项目名或绝对路径>` 从项目根目录启动 Antigravity。共享账号使用 `hpcuser-agy`、独立 HOME、节点本地 SQLite 和私有 tmux 服务。Gemini 4 Carbon 持有主控权，GPT-6.3-Astra 默认以 `ultra` 协作。先调用 `auto-research_astra` 提供的 `astra_cycle`，核对 `release`、`collaboration` 和 `scheduler`。`astra_cycle` 按客户端工作目录识别课题。咨询、实现、续谈和审查四个工具都须显式传入项目绝对路径 `cwd`。

| 工具 | 何时使用 |
| --- | --- |
| `astra_cycle` | 读取本批分析与调度状态，按需提交分析、登记判断或为已保留的候选派发实现任务。 |
| `astra_consult` | 分析指定证据、实验方案或故障。 |
| `astra_code` | 在独立 Git 工作树实现并测试有明确边界的改动。 |
| `astra_resume` | 用 `thread_id` 续接同项目、同目标的可用线程。 |
| `astra_review` | 多卡、长时或跨节点训练前按 `review_id` 独立审查，必要时带 `changes` 定向复审一次。公式核对用 `purpose="alignment"`。 |
| `astra_wait` | 用 `job_id` 查询进度或收取后台结果。 |

本分支默认允许 Codex 以当前用户权限执行命令、读写文件和联网，无需逐次审批。仅在可信的单人账号使用。多人共用账号时，首次运行前将系统仓库的 `config/autonomy.local.json` 设为 `{"full_access":false}`。独立盲评仍只读。实验投递、合并与登记由主控负责。

`PreToolUse` 检查受保护的文件和高风险操作。`Stop` 在符合条件的回合检查目标归属和完成证据。外部直接执行的命令仍需自行核对权限和资源归属。运行 GPU 任务前，先按[集群流程](skills/auto-research/references/cluster_gpu_storage.md)区分双 Slurm 与直连 SSH 模式。

按任务选择 [auto-research](skills/auto-research/SKILL.md)、[astra-collab](skills/astra-collab/SKILL.md) 或 [paper-orchestra](skills/paper-orchestra/SKILL.md)。
