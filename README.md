# Auto Research · HPC 隔离版

> **分支说明**  `shared-hpc` 保存采用独立运行目录的单人部署。[main](https://github.com/realogisosetsuna/antigravity-codex-autoresearch/tree/main) 维护通用版。[对比两个分支](https://github.com/realogisosetsuna/antigravity-codex-autoresearch/compare/main...shared-hpc) 可查看隔离版改动。
>
> 公开分支中的账号、路径、节点、端口、网关和 DNS 均为示例。请按本站环境配置 `config/cluster.local.json`、个人 CLI 包装器与独立 HOME。部署前确认隔离模式已启用。真实配置、凭据、代理订阅、日志、实验和本地 Git 发布设置均不随仓库分发。下文有关节点测量和配额的说明仅供部署参考。

Gemini 4 Carbon 在原 Antigravity 会话里维护目标、调度算力并合并代码。GPT-6.3-Astra 默认以 `ultra` 分析每批结果，提出能区分不同解释的实验，协助实现并独立评审。同一课题只有一个主控。

**本分支默认开启 Codex 全权限，仅适合可信的单人账号。** 恢复备份后，即使没有本地配置，Codex 也能以当前系统用户身份执行命令、读写文件和联网，无需逐次审批。独立 HOME 无法限制子进程的系统权限。多人共用账号时，请在首次运行前将系统仓库的 `config/autonomy.local.json` 设为 `{"full_access":false}`。详见[无人值守权限](docs/astra.md#无人值守权限)和[插件清单](plugins/auto-research/plugin.json)。

**已有项目**先看[交接与维护](AGENT_HANDOFF.md)，保留已绑定的对话、队列和定时检查。**新项目**先在隔离工作区创建未激活的课题，确认研究范围后再开始。

## 快速开始

在 `login01` 使用个人包装器、独立 HOME 和私有 tmux 服务。需要 Bash、Python 3.10+、Git、tmux 以及已登录的 Antigravity CLI 和 Codex CLI。首次部署或换节点先按[安装说明](AGENT_HANDOFF.md#安装到新节点)核实隔离配置。下面的示例假设已经安装。

```bash
WS=/DEMOFS/sharedpool/labgroup/labacct6/hpcuser
cd "$WS/antigravity-codex-autoresearch"
bash scripts/init_experiment.sh demo "在相同训练预算下检验新方法能否改善主指标"
"$WS/bin/agy-research" -P demo -t ar_demo
```

启动器通过 `hpcuser-agy` 进入项目，默认关闭 Antigravity 终端沙箱并允许工具自动执行。在受信任的工作区运行，需要终端沙箱时追加 `--sandboxed`。在主会话中可以这样开始。

> 先读研究计划和目标，列出基线、判定指标、预算、不能触碰的数据和停止条件。先给出可证伪的实验方案，暂不投递训练。

确认方案后，让主控将当前会话 ID 写入 `RESEARCH_GOAL.json` 的 `conversation_id`，将 `active` 设为 `true`，再调用 `astra_cycle` 核对下一步。默认启用 Codex 协作，提交分析会消耗额度。

## 一轮实验怎样推进

```mermaid
flowchart LR
    A[登记实验结果] --> B[Astra 分析证据]
    B --> C[Carbon 记录判断与理由]
    C --> D{统一调度}
    D -->|已有任务| E[收获结果或补验证]
    D -->|值得继续| F[设计并核准下一项实验]
    F --> E
    E --> A
    D -->|停止探索| G[整理结论与核验交付]
```

两种探索工作流共用同一个调度器。调度器只给出下一步，训练由主控在获准的资源范围内执行。探索结束后仍要检查交付条件，负结果同样需要记录。

## 查看当前状态

在仓库根目录另开终端，把 `demo` 换成项目名。以下命令只查询状态，不会请求模型或投递实验。

```bash
P="$PWD/projects/demo"
python3 scripts/project_doctor.py --project-dir "$P"
python3 scripts/session_handoff.py status --project-dir "$P"
python3 scripts/hypothesis_ctl.py next-wave --project-dir "$P"
python3 scripts/research_cycle.py --project-dir "$P"
```

分别看 `concerns` 中的未解决事项、`action` 指定的下一步和 `status` 表示的分析进度。按 `Ctrl+B` 再按 `D` 可离开 tmux。重连同一会话使用 `tmux -L hpcuser_ar attach-session -t ar_demo`。

## 按任务查阅

| 我要做什么 | 入口 |
| --- | --- |
| 恢复主控、主控代际交接（消除长会话降智）、部署新节点或迁移旧项目 | [交接与维护](AGENT_HANDOFF.md) |
| 登记结果、处理待收队列、选择候选或停止探索 | [实验与调度](docs/experiments.md) |
| 分配 Codex 工作、选择窗口、找回后台任务 | [Astra 协作](docs/astra.md) |
| 核对节点、显卡归属、本地盘与跨节点作业 | [集群操作](plugins/auto-research/skills/auto-research/references/cluster_gpu_storage.md) |
| 检查归因、评审、完整性审计或回放历史决策 | [证据与结项](docs/evidence.md) |
| 查看插件版本、六个 MCP 工具与运行规则 | [插件说明](plugins/auto-research/README.md) |
| 了解独立 HOME、SQLite、代理与离线计算节点的设计 | [共享节点架构](docs/SHARED_NODE_ARCHITECTURE.md) |

默认在 `projects/` 下为每个课题建立独立 Git 仓库。项目、机器配置和运行日志由系统仓库忽略。私有任务回执另存于隔离工作区，复制系统仓库不会迁移这些记录。
