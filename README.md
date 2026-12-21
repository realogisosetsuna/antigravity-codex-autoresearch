# Auto Research

在 Linux 上用 Antigravity CLI 和 Codex CLI 管理长程科研项目。Carbon 在原主会话里维护实验计划、调度资源和合并代码。Astra 分析每批结果，提出能区分不同解释的实验，参与实现与独立评审。

**已有项目**先看[恢复与交接](AGENT_HANDOFF.md)。**第一次使用**从下方创建一个未激活的项目，检查目标后再开始实验。

## 快速开始

准备好 Bash、Python 3.10+、Git、tmux，并确认 `agy` 和 `codex` 已安装、已登录。安装脚本会写入 `~/.agents/plugins.json`，并替换同名启动器和两个权限配置链接。已有自定义配置时先看[安装说明](AGENT_HANDOFF.md#安装到新节点)。

```bash
git clone https://github.com/realogisosetsuna/antigravity-codex-autoresearch.git ~/auto_research
cd ~/auto_research
bash install.sh
export PATH="$HOME/.local/bin:$PATH"
bash scripts/init_experiment.sh demo "在相同训练预算下检验新方法能否改善主指标"
```

Codex 后台任务权限可在本机单独配置。启用全权限后，命令与联网无需交互审批，进程拥有当前用户的文件读写权限。详见[无人值守权限](docs/astra.md#无人值守权限)。

这会创建独立的 Git 仓库 `projects/demo`。启动器默认使用 `auto` 模式，关闭 Antigravity 终端沙箱，并将主目录和系统仓库加入工作区。在可信环境中运行，需要终端沙箱时追加 `--sandboxed`。

```bash
agy-research -P demo -t ar_demo
```

在主会话里先说明研究边界。例如可以发送下面这段话。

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

分别看 `concerns` 中的未解决事项、`action` 指定的下一步、`status` 表示的分析进度。在 tmux 中先按 `Ctrl+B` 再按 `D` 可离开会话。断开终端后用 `tmux attach-session -t ar_demo` 回到仍在运行的原会话。

## 按任务查阅

| 我要做什么 | 入口 |
| --- | --- |
| 恢复主控、主控代际交接（消除长会话降智）、部署新节点或迁移旧项目 | [交接与维护](AGENT_HANDOFF.md) |
| 登记结果、处理待收队列、选择候选或停止探索 | [实验与调度](docs/experiments.md) |
| 分配 Codex 工作、选择窗口、找回后台任务 | [Astra 协作](docs/astra.md) |
| 核对节点、显卡归属、本地盘与跨节点作业 | [集群操作](plugins/auto-research/skills/auto-research/references/cluster_gpu_storage.md) |
| 检查归因、评审、完整性审计或回放历史决策 | [证据与结项](docs/evidence.md) |
| 查看插件版本、六个 MCP 工具与运行规则 | [插件说明](plugins/auto-research/README.md) |

项目保存在 `projects/` 下各自的 Git 仓库中。系统仓库忽略项目、机器配置和运行日志。私有任务回执另存于用户状态目录，复制系统仓库不会迁移这些记录。
