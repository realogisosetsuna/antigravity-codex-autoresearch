# Antigravity × Codex Auto Research Hub (`v2.3` — ScientistTwo-Enhanced)

> **分支说明**  `shared-hpc` 维护多人共用账号下的隔离版。[main](https://github.com/realogisosetsuna/antigravity-codex-autoresearch/tree/main) 维护通用版。[对比两个分支](https://github.com/realogisosetsuna/antigravity-codex-autoresearch/compare/main...shared-hpc) 可查看隔离版改动。
>
> 公开分支中的账号、路径、节点、端口、网关和 DNS 均为示例。请按本站环境配置 `config/cluster.local.json`、个人 CLI 包装器与独立 HOME。部署前确认隔离模式已启用。真实配置、凭据、代理订阅、日志、实验和本地 Git 发布设置均不随仓库分发。下文有关节点测量和配额的说明仅供部署参考。

一套同时适配**多人共享账号 HPC 超算集群（Slurm + Lustre + 隔离 Wrapper）**与**单人/多机直连 Linux GPU 集群**的 **双 CLI 异构智能体长程自治科研框架（Auto Research）**：由 **Google Antigravity CLI (`agy` / Gemini 4 Carbon)** 担任长视野主控编排与科学实验管理，通过零依赖本地 **Stdio MCP** 无缝调度 **OpenAI Codex CLI (`codex` / GPT-6.3-Astra `ultra`)** 担任核心算法实现、独立审稿与疑难卡点破局专家。

> 当前节点（`login01` + `an*` 离线 A800 集群 + `labacct7` 多人共享账号 + Lustre `/DEMOFS`）的详细架构改造与性能分析见：[`docs/SHARED_NODE_ARCHITECTURE.md`](docs/SHARED_NODE_ARCHITECTURE.md)。

---

## v2.3 上下文管理

### 直接使用 Codex CLI

安装脚本在隔离配置指定的 Codex 目录添加三个可选配置，保留同名自定义文件。共享账号下请在下列命令中使用个人包装器 `hpcuser-codex` 替代 `codex`。以下命令仅选择 Astra 模型与窗口，权限和推理档位继续读取现有配置。

```bash
codex -p astra-272k
codex -p astra-512k
codex -p astra-872k
```

如需固定只读审查权限，可以使用 `codex -p astra-ro -c model_context_window=872000`。个人配置文件位于 `$CODEX_HOME/<name>.config.toml`，隔离模式使用 `RuntimeProfile.codex_home`，通用模式默认使用 `~/.codex`。当前 CLI 仍支持单次 `-c` 覆盖，帮助已标记为弃用。优先用具名配置。用 `/status` 检查用量，`/compact` 可压缩历史。个人默认窗口没有随安装改变。

### Auto Research 任务

`astra_consult`、`astra_review`、`astra_code`、`astra_resume` 共用以下可选参数。已有任务不受影响。`astra_wait` 只读取原任务的判断与结果。

| context_profile | 新任务行为 |
|---|---|
| 省略 | 读取项目策略，默认 shadow，仅建议并继承 CLI 设置 |
| inherit | 继承 CLI 设置 |
| standard | 指定当前模型的默认窗口 |
| extended | 指定当前模型允许的最大窗口 |
| auto | 根据预算和证据能否拆分进行选择 |

```json
{
  "context_profile": "auto",
  "context_budget": {
    "evidence": {"papers": 60000, "code": 40000, "results": 100000},
    "tool_tokens": 16384,
    "reply_tokens": 8192,
    "requires_joint_context": true
  }
}
```

以上为附加字段。给出必须同时保留的额外 token 估计，不重复计算提示中的内容。支持 `history_tokens` 覆盖历史估计，`evidence.other` 用于其他材料。先用索引和脚本提取所需行。不要传文件原文、密钥、盲测输入、音频或权重作为预算。估算器不遍历项目材料。

- 从 `models_cache.json` 读取模型上限和有效比例。缺失时保留 CLI 原设置并给出原因。以 Astra 6.3 的 272000、872000 和 95% 为例，标准有效预算 258400 的 70% 为 180880。预估超过这一值且必须联合对照时，auto 选择 872000。可分块的任务建议拆分。若预估超过自动选择的容量，先返回拆分提示，不启动任务。推理档位与窗口独立选择。
- 提示按 UTF-8 字节数除以三向上取整。新对话暂留 16384 给系统说明，工具和回答默认各留 16384 和 8192。估计值不代表实际输入。续接优先沿用当前项目同一线程的窗口及最近一次用量，换档时新开线程并交接目标、约束、对照、证据和待办。无记录的旧线程保持 CLI 原行为。
- 可将 `config/context.example.json` 复制为 Git 忽略的 `config/context.local.json`，按项目真实根目录选择策略。优先级从高到低为本次参数、单项目策略、default、shadow。回退时将策略改为 shadow 或 inherit。模型缓存与项目策略均按调用读取。
- 私有任务状态的 `context` 保存估计、选择理由、请求值、客户端有效值及验证状态。`cli_usage` 可包含该线程的累计值。`turn_usage` 仅在能够计算时记录本轮增量。用量和压缩次数缺失时保持未知。窗口回执与预期不同会标记 mismatch，不自动重放。只查询指定线程的本地用量事件，仅读取尾部至多 4 MiB，不复制会话原文。

预览策略与汇总本项目数据，无需调用模型或 GPU

```bash
python3 scripts/context_report.py --project-dir "$PROJECT" --joint --evidence-tokens 200000
python3 scripts/context_report.py --project-dir "$PROJECT" --profile auto --joint --evidence-tokens 200000
```

## v2.2 任务恢复与资源协调

- 新提交的 Astra 调用由独立本地进程监管。MCP 重载后在原项目通过准确的任务 ID 查询。失联时核实已产生的副作用，避免重复派单。只对尚未创建线程且未执行工具的只读网络失败重试一次。原生审查失败后由主控判断是否另起咨询。
- 仅在直连 SSH 模式下使用 `cluster_ctl.py exec --gpus` 或 `launch-bg` 从课题目录提交前台计算命令。不要在命令内再次后台化。节点确认磁盘、项目占用和已配置的 Broker 授权后启动，允许同项目同工作区的已批准并发。拒绝无法确认归属的申请。系统不会接管存量训练或自动归还显卡。
- 可选 `--min-free-gb 50` 指定工作盘余量，重复 `--expect metrics.json` 列出必须新写入的非空文件。用 `check-job --node <node> --pid <pid> --job-id <job_id>` 核对回执。检查输出中 RUNNING 为运行中，SUCCEEDED 为命令与文件检查通过，FAILED 为命令失败，UNCONFIRMED 需复核进度或产物，LOST 需人工确认进程身份。旧 PID 仅查询存活，科学结论另行审计。
- 直连节点作业记录写入对应隔离工作区或普通用户目录下的 `.local/state/auto-research/cluster`。新建日志文件仅当前用户可读写。保留旧版日志原有权限，未自动迁移。运行状态可能包含研究数据，请勿公开。

## v2.1 兼容升级

新项目使用版本化目标与严格结项检查。已有项目默认保留旧版 Stop 行为。按需在本地创建 Git 忽略的 `config/research.local.json`，键为项目真实绝对路径，值为 `legacy`、`shadow` 或 `enforce`。Shadow 模式沿用旧的 Stop 决策，仅向私有目录记录新版判断。不要直接改写历史台账。

```bash
python3 scripts/project_doctor.py --project-dir "$PROJECT"
python3 scripts/project_doctor.py --project-dir "$PROJECT" --record
python3 scripts/project_doctor.py --project-dir "$PROJECT" --record --decision hold --reason "missing control" --next-test "matched budget" --budget "2 GPU hours"
python3 -m unittest discover -s tests -v
```

`--record` 生成私有交接摘要、目标历史和证据差异。状态目录由报告的 private_state 字段给出，隔离模式默认位于个人工作区，通用模式位于用户目录。两者均使用 `.local/state/auto-research`。目标改变时更新 `goal_version`。主体目标、约束与验收口径共同决定签核版本。不要手动编辑派生摘要。启动或恢复后核对项目与预算，记录关键判断及原因。

`log_experiment.py` 支持 `--run-id`、`--seed`、`--gpu-hours` 和可重复的 `--evidence-file`。同一比较的同内容重放不重复计数，变更结果请使用独立实验 ID。私有记录保存证据摘要。历史 dirty 状态不能单独证明可复现。

`integrity_audit.py` 将报告绑定至目标、台账、计划、评测锁、稿件、引用库、映射源码及 `evidence_files` 中指定的输入。只登记允许读取的文件，不登记封存数据。启用 `require_integrity_audit` 后可以按需要求 `require_alignment`、`require_online` 和 `require_reproduction`。复现要同时指定可信的 `--repro-cmd` 和目标中的 `reproduction_metrics` 数组，每项包含 file、key、expected、atol。报告验证文件数值与容差，独立语义审查仍由研究者负责。

## 核心架构设计

```mermaid
flowchart LR
    U["用户调研 / 计划 Markdown"] --> L["agy-research (独立 tmux -L hpcuser_ar + 24/7 Mihomo)"]
    L --> C["Gemini 4 Carbon (hpcuser-agy 隔离主控)"]
    C <-->|"Stdio MCP (JSON-RPC 2.0, 3600s + astra_wait)"| M["codex_astra_mcp.py (多线程流式 + 本地 ext4 SQLite + 原生 Rust codex)"]
    M -->|"read-only / --worktree"| A["GPT-6.3-Astra (ultra)"]
    C -->|"PreToolUse 多租户/越界护栏"| G["pre_tool_guard.py"]
    C -->|"双池探索、归因消融、模拟审稿"| W["ScientistTwo workflows"]
    C -->|"Stop 质量门禁"| S["stop_goal_gate.py"]
    C -->|"Slurm 归属安全调度 + 活跃节点 GPU 探针"| K["cluster_ctl.py (Slurm / SSH / Lustre + /dev/shm)"]
    C <--> B["共享 Lustre 实验记忆总线 (RESEARCH_PLAN / GOAL / HYPOTHESIS_TREE / EXPERIMENTS.tsv / CANONICAL_STORYLINE)"]
    A <--> B
```

### 核心特性
1. **共享账号零泄漏全链路隔离（Shared-UID Zero-Leakage Isolation）**
   - `scripts/ar_config.py` 自动识别 `hpcuser` 隔离工作区：即使从共享登录 Shell（`$HOME=/HOME/labgroup/labacct7`）直接运行 `./install.sh` 或 `agy-research`，所有启动器软链、插件配置、缓存、日志与代理状态均 100% 限制在 `/DEMOFS/sharedpool/labgroup/labacct6/hpcuser` 内，**零触碰共享 `$HOME`**。
   - `agy-research` 默认通过 `hpcuser-agy` 启动并使用独立 `tmux -L hpcuser_ar -f config/tmux.conf` 服务实例，与同 UID 其他成员共享的默认 `tmux` 完全隔离。
2. **Lustre 极速无锁 Carbon × Astra (`ultra`) 协同（`mcp/codex_astra_mcp.py`）**
   - 直接定位并缓存原生静态 Rust `codex` 二进制至节点本地 ext4（`/var/tmp/hpcuser-ar-...`），绕开 Lustre 上 `4.3s` 的 Node.js ESM 包装开销（启动降至 `<20ms`）；
   - 通过 `--no-daemon` 与独立本地 `sqlite_home` 彻底消除 Lustre SQLite `SIGBUS` 及交互式 `221 MB` 历史库快照阻塞（省去每次调用 `40–60s` 额外等待），同时复用 `hpcuser/.codex/auth.json` 保持 OAuth 刷新一致；
   - 暴露 `astra_consult`（只读审阅/数学核验）、`astra_code`（默认 `--worktree` 隔离实现）、`astra_resume`（多轮连续推演）、`astra_review`（长训前独立代码/数据泄漏审计）与 **`astra_wait`**（长时推理异步轮询与超时无损恢复）：插件层显式声明 `timeoutSeconds: 3600`（打破客户端默认 `3m0s` 截断），服务端采用多线程流式 JSONL 执行器、按推理强度强制超时下限（`ultra >= 1800s`、默认 `2400s`）、每 15s 发送 `notifications/progress` 心跳，并支持 `background=true` 非阻塞启动 + `astra_wait(job_id="<job_id>")` 按任务 ID 拉取状态或完整结果。
3. **两道多租户确定性生命周期护栏（`hooks.json`）**
   - `PreToolUse`（`pre_tool_guard.py`）：硬拦截越出 `hpcuser` 工作区的写/删操作、硬拦截同 UID 误伤命令（`scancel -u`、`pkill -u`、`killall`、未隔离 `tmux kill-server`、共享 `systemctl --user`）、保护 OAuth/代理订阅密钥不回显、拦截 `codex danger-full-access`，同时支持配置放行归属本工作区的非交互 `sbatch`。
   - `Stop`（`stop_goal_gate.py`）：按课题的 `RESEARCH_GOAL.json` 检查实验进度、必交产物和启用的质量门禁。
4. **Slurm 离线计算节点 + Lustre/`/dev/shm` 高性能控制器（`scripts/cluster_ctl.py`）**
   - 原生支持 **Slurm 模式**（`status` 自动区分 `hpcuser` 作业与同账号他人作业，并对已分配 RUNNING 节点自动 SSH 探测实时 `A800` 显存/利用率；`slurm-submit` 自动注入 `HF_HUB_OFFLINE=1` 与 `/dev/shm/hpcuser_${SLURM_JOB_ID}` 504GiB 内存盘缓存清理、支持 `gpu08` 2 小时 `--dependency=afterany` 自动续跑链；`slurm-cancel` 强制校验归属防止误杀同门作业）以及 **直连多节点 SSH 模式**。
5. **不依赖 `systemd --user` 与笔记本 SSH 隧道的 24/7 本地代理（`proxy/setup_local_mihomo.py`）**
   - 采用 `setsid` + `flock` 自愈用户态守护进程（规避共享账号 `Linger=no` 与 `systemd --user` 泄漏），默认监听独立端口 `127.0.0.1:28432`（纯单区锁定低倍率**日本 `1x` 专线出口**，`300ms` 迟滞容差 + `30min` 低频检测），自动提取订阅源私有 `hosts:` 与 `dns.nameserver-policy:`（在 `login01` 自动挂载 `#HPC-GATEWAY` 代理链并内置 15 分钟周期 `sync-dns` 热同步），未启动时自动回退至个人隧道 `127.0.0.1:18432`。

---

## 在共享节点使用 Astra 6.3

本地版本基于上游 [ScientistTwo 更新 46426dc](https://github.com/realogisosetsuna/antigravity-codex-autoresearch/commit/46426dc) 和 [Astra 更新 c519b4e](https://github.com/realogisosetsuna/antigravity-codex-autoresearch/commit/c519b4e)。`astra` MCP 的四个任务入口均显式传递模型和推理档位，包括 `astra_resume` 接续已有线程。默认值为 `gpt-6.3-astra` 和 `ultra`。可用 MCP 进程环境变量 `ASTRA_MODEL` 和 `ASTRA_REASONING_EFFORT` 覆盖。

- 通常保留 `ultra`。普通任务默认 2400 秒，上限 3600 秒。需要并行处理时设置 `background=true`。
- 对有明确停止条件、预算和验收命令的多步工作，可以指定 `reasoning_effort="persistent"`。它立即返回任务 ID，默认和最长运行时间均为 7200 秒，最短可设 30 秒。
- 保存每个 `job_id` 并使用 `astra_wait(job_id="<job_id>", wait_sec=600)`。单次等待最多 3540 秒。并发时 `latest` 可能指向另一任务。取消或超时后的部分输出不能作为通过证据。
- 升级时用 `bash scripts/sync_plugin.sh` 同步隔离安装。已打开的会话先取回后台结果，空闲后在 Antigravity 的 `/mcp` 中重载服务。若仍显示旧注册名，可在新会话加载 `astra`。重新连接同一 tmux 会话不会自动重载 Python 进程。

## ScientistTwo 课题流程

1. 从仓库根目录运行 `bash scripts/init_experiment.sh <topic> "<目标>"`。新项目保留 Slurm 目录，另有 `paper/`、13 列实验台账、假设树和归因记录。把目标、会话 ID 和验收条件写入 `RESEARCH_GOAL.json`。
2. 复现子集及全量基线后，用 `scripts/lock_eval_protocol.py lock` 记录评测代码和划分清单的 SHA-256。PreToolUse 保护已锁文件，`verify` 可复核哈希。
3. 用 `scripts/hypothesis_ctl.py` 管理假设。每轮从成功与失败记录演化一个候选，搭配一个高新颖度种子。子集通过后晋级全量，允许两轮工程修正，第三次请求修正时淘汰。通过 `scripts/log_experiment.py` 写入阶段、父假设和轮次。
4. 用 Antigravity 的 `run_workflow` 调用 `workflows/evolutionary_discovery_wave.py`、`ablation_attribution_critic.py` 和 `peer_review_rebuttal_loop.py`。传入绝对路径 `project_dir`。对全量胜出方案执行单因素消融，将负面结果写入 `CANONICAL_STORYLINE.md`。按 [paper-orchestra](plugins/auto-research/skills/paper-orchestra/SKILL.md) 进行最多两轮跨模型模拟评审，用补充实验回应实证问题。
5. 运行 `scripts/integrity_audit.py` 检查实验分数来源、评测协议、论文引用和公式到实现的映射。可选 `--repro-cmd`、`--require-eval-lock`、`--require-alignment-file` 和登录节点上的 `--online`。检查报告中的警告，尤其是未能联网核实的引用。

### 正在运行的 v1 课题

先运行 `python3 scripts/migrate_project_v2.py --project-dir "$project_dir" --dry-run` 核对阶段推断。去掉 `--dry-run` 只补齐缺失的假设树和归因文档，保留原目标及 10 列台账。仍有写入进程时保留 10 列格式。只有显式加 `--upgrade-tsv` 才备份并升级为 13 列。

与上游一致，默认按项目选择门禁。对有目标文件的课题，可用 `--enable-gates eval_lock,ablation,peer_review,integrity_audit` 选择检查项。设置 `min_full_good_experiments` 可要求全量胜出数。对已激活的目标，提前声明 `completed=true` 无法跳过启用的门禁。详见 [课题操作说明](plugins/auto-research/skills/auto-research/SKILL.md)。

---

## 在当前节点（`login01`）快速启用与日常使用

### 1. 一键安装与全链路自检（已完成初始化，可随时幂等重跑）
```bash
cd /DEMOFS/sharedpool/labgroup/labacct6/hpcuser/antigravity-codex-autoresearch
bash ./install.sh
```

### 2. 配置 24/7 脱离笔记本 SSH 反向隧道的本机常驻代理（推荐）
`mihomo` 二进制已自动私有化安装至 `/DEMOFS/sharedpool/labgroup/labacct6/hpcuser/bin/mihomo`，只需在终端输入一次订阅链接或导入 YAML（配置保存在 `hpcuser/.isolated-agy/mihomo/config.yaml`，权限 `0600`）：
```bash
# 方式 A：隐藏输入 Clash 订阅 URL（不回显、不留 bash_history）
python3 /DEMOFS/sharedpool/labgroup/labacct6/hpcuser/antigravity-codex-autoresearch/proxy/setup_local_mihomo.py setup --prompt-url

# 方式 B：导入已有 Clash YAML 文件
python3 /DEMOFS/sharedpool/labgroup/labacct6/hpcuser/antigravity-codex-autoresearch/proxy/setup_local_mihomo.py setup --import-yaml /path/to/clash.yaml

# 查看常驻守护进程与 AI 端点连通性（或手动触发订阅私有 DNS 热同步）
python3 /DEMOFS/sharedpool/labgroup/labacct6/hpcuser/antigravity-codex-autoresearch/proxy/setup_local_mihomo.py status
python3 /DEMOFS/sharedpool/labgroup/labacct6/hpcuser/antigravity-codex-autoresearch/proxy/setup_local_mihomo.py sync-dns
```

### 3. 启动后台持久自治科研会话（独立 `tmux -L hpcuser_ar`）
```bash
# 启动或重连名为 ar_demo_study 的持久会话（脱离默认 tmux，按 Ctrl+B 松开再按 D 退回后台）
/DEMOFS/sharedpool/labgroup/labacct6/hpcuser/bin/agy-research -t ar_demo_study

# 一键体检隔离环境、活跃会话、代理状态与个人 Slurm 队列
/DEMOFS/sharedpool/labgroup/labacct6/hpcuser/bin/agy-research --doctor
```

### 4. 在会话中投递研究计划启动闭环（示例：接手 `example_research_plans` 交接文档）
```text
/plan 请阅读 /DEMOFS/sharedpool/labgroup/labacct6/hpcuser/example_research_plans/Example_AutoResearch_Handoff.md，
在 projects/ 下初始化新课题 demo_study，将交接文档归档至 docs/ 并提炼 RESEARCH_PLAN.md，
在登录节点检查所需权重与环境缓存，运行 cluster_ctl.py status 查看 Slurm 队列与 gpu08 状态，
调用 astra_consult (ultra) 联合审查 MVP 实验与数据防泄漏方案后给出执行计划。
```
确认后输入 `/goal` 将 `RESEARCH_GOAL.json` 设为 `active=true` 并绑定当前会话 ID，即可交由 Carbon × Astra 24/7 自主推进实验、Slurm 投递续跑与 `EXPERIMENTS.tsv` 台账记录。
