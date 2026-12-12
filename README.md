# Antigravity × Codex Auto Research Hub (`v3.2.1` — ScientistTwo-Enhanced)

Carbon 维护主工作树、既定实验队列与资源调度。每批新结果交给 GPT-6.3-Astra Ultra 独立分析，Codex 同时承担候选设计、独立评审和受限实现。调度器统一核对实验预算、待收结果和停止条件。

---

## v2.3 上下文管理

### 直接使用 Codex CLI

安装脚本添加三个可选配置，并保留同名自定义文件。以下命令仅选择 Astra 模型与窗口，权限和推理档位继续读取现有配置。

```bash
codex -p astra-272k
codex -p astra-512k
codex -p astra-872k
```

如需固定只读审查权限，可以使用 `codex -p astra-ro -c model_context_window=872000`。个人配置文件位于 `$CODEX_HOME/<name>.config.toml`，默认目录是 `~/.codex`。当前 CLI 仍支持单次 `-c` 覆盖，帮助已标记为弃用。优先用具名配置。用 `/status` 检查用量，`/compact` 可压缩历史。个人默认窗口没有随安装改变。

### Auto Research 任务

`astra_consult`、`astra_review`、`astra_code`、`astra_resume` 共用以下可选参数。已有任务不受影响。`astra_wait` 只读取原任务的判断与结果。

| context_profile | 新任务行为 |
|---|---|
| 省略 | 读取项目策略，默认 auto，按预算实际选窗 |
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
- 可将 `config/context.example.json` 复制为 Git 忽略的 `config/context.local.json`，按项目真实根目录选择策略。优先级从高到低为本次参数、单项目策略、default、auto。显式继承 CLI 时选 inherit。模型缓存与项目策略均按调用读取。
- 私有任务状态的 `context` 保存估计、选择理由、请求值、客户端有效值及验证状态。`cli_usage` 可包含该线程的累计值。`turn_usage` 仅在能够计算时记录本轮增量。用量和压缩次数缺失时保持未知。窗口回执与预期不同会标记 mismatch，不自动重放。只查询指定线程的本地用量事件，仅读取尾部至多 4 MiB，不复制会话原文。

预览策略与汇总本项目数据，无需调用模型或 GPU

```bash
python3 scripts/context_report.py --project-dir "$PROJECT" --joint --evidence-tokens 200000
python3 scripts/context_report.py --project-dir "$PROJECT" --profile auto --joint --evidence-tokens 200000
```

## v2.2 任务恢复与资源协调

- 新提交的 Astra 调用由独立本地进程监管。MCP 重载后在原项目通过准确的任务 ID 查询。失联时核实已产生的副作用，避免重复派单。只对尚未创建线程且未执行工具的只读网络失败重试一次。原生审查失败后由主控判断是否另起咨询。
- 使用 `cluster_ctl.py exec --gpus` 或 `launch-bg` 从课题目录提交前台计算命令。不要在命令内再次后台化。节点确认磁盘、项目占用和已配置的 Broker 授权后启动，允许同项目同工作区的已批准并发。拒绝无法确认归属的申请。系统不会接管存量训练或自动归还显卡。
- 可选 `--min-free-gb 50` 指定工作盘余量，重复 `--expect metrics.json` 列出必须新写入的非空文件。用 `check-job --node <node> --pid <pid> --job-id <job_id>` 核对回执。检查输出中 RUNNING 为运行中，SUCCEEDED 为命令与文件检查通过，FAILED 为命令失败，UNCONFIRMED 需复核进度或产物，LOST 需人工确认进程身份。旧 PID 仅查询存活，科学结论另行审计。
- 节点作业记录写入用户目录下的 `.local/state/auto-research/cluster`。新建日志文件仅当前用户可读写。保留旧版日志原有权限，未自动迁移。运行状态可能包含研究数据，请勿公开。

## v3.2 存量切换与结项

所有项目执行 enforce。旧的 research.local.json 不能再切换模式。主控在原项目目录调用 astra_cycle 读取当批结果和调度动作。新分析使用 submit=true，阅读后提供 job_id、ack、reason。新建项目应在激活时绑定 conversation_id。只在批准的项目上启用自动调用，分析会消耗 Codex 额度。

```bash
python3 scripts/project_doctor.py --project-dir "$PROJECT"
python3 scripts/project_doctor.py --project-dir "$PROJECT" --record
python3 scripts/project_doctor.py --project-dir "$PROJECT" --record --decision hold --reason "missing control" --next-test "matched budget" --budget "2 GPU hours"
python3 -m unittest discover -s tests -v
```

`--record` 生成私有交接摘要、目标历史和证据差异。状态目录由报告的 private_state 字段给出，默认为用户目录下的 `.local/state/auto-research`。目标改变时更新 `goal_version`。主体目标、约束与验收口径共同决定签核版本。不要手动编辑派生摘要。启动或恢复后核对项目与预算，记录关键判断及原因。

`log_experiment.py` 支持 `--run-id`、`--seed`、`--gpu-hours` 和可重复的 `--evidence-file`。同一比较的同内容重放不重复计数，变更结果请使用独立实验 ID。私有记录保存证据摘要。历史 dirty 状态不能单独证明可复现。

`integrity_audit.py` 将报告绑定至目标、台账、计划、评测锁、稿件、引用库、映射源码及 `evidence_files` 中指定的输入。只登记允许读取的文件，不登记封存数据。启用 `require_integrity_audit` 后可以按需要求 `require_alignment`、`require_online` 和 `require_reproduction`。复现要同时指定可信的 `--repro-cmd` 和目标中的 `reproduction_metrics` 数组，每项包含 file、key、expected、atol。报告验证文件数值与容差，独立语义审查仍由研究者负责。

## 核心架构设计

```mermaid
flowchart LR
    U["用户调研 / 计划 Markdown"] --> L["agy-research (tmux + 24/7 Sticky-JP Mihomo)"]
    L --> C["Gemini 4 Carbon (Antigravity 主控)"]
    C <-->|"多线程 Stdio MCP (60m 超时 + astra_wait)"| M["codex_astra_mcp.py"]
    M -->|"read-only / --worktree"| A["GPT-6.3-Astra (ultra)"]
    C -->|"评测防篡改锁 + 安全闸门"| G["pre_tool_guard.py + EVAL_PROTOCOL.lock.json"]
    C -->|"调度决策 -> 配对归因 -> 独立评审"| W["Workflows (Evolution / Ablation Critic / Peer Review)"]
    C -->|"四维 CoE 终审门禁"| S["stop_goal_gate.py + integrity_audit.py"]
    C -->|"零回显跨节点调度"| K["cluster_ctl.py (node1..nodeN / NAS / Priority Broker)"]
    C <--> B["共享科研记忆总线 (PLAN / GOAL / HYPOTHESIS_TREE / EXPERIMENTS.tsv / CANONICAL_STORYLINE)"]
    A <--> B
```

### 核心特性
1. **异构双旗舰单写者协同（Carbon × Astra `ultra`）**
   - Python 3.10+ 标准库实现。四个模型任务工具、一个回执查询工具和一个协作决策工具。
     - `astra_consult`：严格 `read-only` 沙盒下的实验方案审阅、数学推导验算与 NaN/不收敛根因诊断，返回 `thread_id`（支持长时同步等待或 `background=true` 异步投递）；
     - `astra_code`：默认启用 `--worktree` 在独立 Git worktree 中编写复杂核心模块与单元测试（自动开启受控网络，避免与主工作树发生双写冲突）；
     - `astra_resume`：基于 `thread_id` 进行多轮连续技术辩论与迭代调优；
     - `astra_review`：启动耗时多卡或跨节点训练前的独立第三方 Code Review（专查数据泄漏、评估口径错误、广播/DDP 隐患与路径越界）；
     - `astra_wait`：轮询查看后台 Astra 任务实时 JSONL 进度、等待完成或按本项目当前会话的最近任务（`"latest"`）取回结果。
2. **两道确定性生命周期护栏（`hooks.json`）**
   - `PreToolUse`（`pre_tool_guard.py`）：硬拦截删除根目录/冻结只读原料盘、拦截终端回显凭据/代理订阅配置、拦截 `codex` 以 `danger-full-access` 裸奔、保护后台自动占卡守护进程红线；常规科研命令显式返回 `allow` 实现无人值守零卡顿。
   - `Stop`（`stop_goal_gate.py`）：读取课题 `RESEARCH_GOAL.json` 中的最小实验轮数（`min_experiments`）与必交产物清单，未达标时自动将 Agent 拉回科学实验闭环（遵守 `continuationActive` 防死循环锁）。
3. **跨节点零回显 GPU 与存储控制器（`scripts/cluster_ctl.py`）**
   - 单机开箱即用（自动探测本机 GPU 与磁盘），配置 `config/cluster.local.json` 后支持多节点并发巡检（`status`）、智能选卡（`recommend-gpus`）、识别备用占卡服务（`RESERVED_BY_US` vs `EXCLUDED_IN_USE`）、后台脱离终端拉起训练（`launch-bg`，自动注入 `CUDA_DEVICE_ORDER=PCI_BUS_ID`）、状态与日志巡检（`check-job`）以及 `rsync` 传数（`sync`）。
4. **24/7 脱离客户端休眠的常驻守护（`tmux` + `proxy/setup_local_mihomo.py`）**
   - 一键部署用户级 `systemd` 常驻 `mihomo`（Clash Meta）代理服务（默认 `127.0.0.1:27890`，自动同步订阅源专属 `nameserver-policy` 自定义 DNS，纯单区锁定低倍率**日本 `1x` 专线出口**，采用 `300ms` 迟滞容差 + `30min` 低频检测并关闭全节点后台轮询，同时注入内网 `NO_PROXY`），彻底摆脱笔记本 SSH `-R` 反向代理休眠断流与出口频繁跳变问题。
5. **统一实验调度**
   - 两个探索工作流调用同一个 hypothesis_ctl.py。每次决策最多保留一个优先设计，先查待收结果与剩余预算。
   - 归因比较核对匹配因素与不确定性，独立评审从原始回执计算均分并检查关键问题。
   - 迁移脚本先核对原始字段、备份和恢复副本。已完成项目保留历史结论，未完成项目要对最新证据重新签核。

---

## 目录结构

```text
auto_research/
├── install.sh                               # 跨节点一键初始化、模板渲染、插件安装与全链路自检脚本
├── bin/
│   └── agy-research                         # 启动入口（默认 --mode auto、免沙盒跨节点调度、智能探测本机 27890 代理、支持 -t tmux）
├── config/
│   ├── cluster.example.json                 # 集群节点、共享存储与自动占卡配置模板（复制为 cluster.local.json 生效）
│   └── cluster.local.json                   # [Git 忽略] 本机/本集群私有拓扑配置
├── mcp/
│   └── codex_astra_mcp.py                   # 零依赖 Stdio MCP Server（默认 gpt-6.3-astra + ultra）
├── hooks/
│   ├── pre_tool_guard.py                    # PreToolUse 确定性安全闸门
│   └── stop_goal_gate.py                    # Stop 目标完成度门禁（支持课题内与父目录会话自动发现）
├── proxy/
│   └── setup_local_mihomo.py                # 本机 24/7 常驻 Mihomo (Clash Meta) 一键部署与连通性体检工具
├── plugins/
│   └── auto-research/                       # 原生 Antigravity 插件包（含 MCP 模板、Hooks 模板、常驻规则与 2 个协同 Skills）
├── scripts/
│   ├── ar_config.py                         # 可重定位路径与集群配置加载器
│   ├── cluster_ctl.py                       # 多节点/单节点 GPU 巡检、后台任务投递与 rsync 同步工具
│   ├── init_experiment.sh                   # 一键初始化带 Git 首提交 + 数据盘软链 + 共享记忆总线的课题仓库
│   ├── log_experiment.py                    # 规范化写入/查看 EXPERIMENTS.tsv 实验台账
│   ├── sync_plugin.sh                       # 渲染本机绝对路径并校验、安装、启用 auto-research 插件
│   └── self_check.py                        # 端到端回归自检套件
├── templates/                               # 共享实验记忆总线模板（RESEARCH_PLAN.md / RESEARCH_GOAL.json / EXPERIMENTS.tsv / BLOCKERS.md）
├── workflows/
│   └── dual_hypothesis_tournament.py        # Antigravity run_workflow 脚本：统一调度和 Astra 交叉评审
├── codex_profiles/                          # Codex 权限与可选窗口配置
├── logs/                                    # [Git 忽略] 旧版审计与 Hook 日志
└── projects/                                # [Git 忽略] 具体科研子课题实验仓库目录
```

---

## 在任意新节点快速部署复用（3 步到位）

### 前置条件
目标 Linux 节点已安装 Python 3.10+、`git`、`tmux`，以及：
- **Antigravity CLI (`agy`)**：`curl -fsSL https://antigravity.google/cli/install.sh | bash`（首次运行 `agy` 完成登录，建议在 `/model` 中切换为 `Gemini 4 Carbon`）
- **OpenAI Codex CLI (`codex` 0.177.1 或更新版本)**：安装后执行 `codex login` 完成认证

### 第 1 步：拉取仓库并执行一键安装
无论目标节点主目录在 `/home/<user>` 还是 `/mnt/workspace/<user>`，克隆到任意位置后直接运行 `./install.sh`：

```bash
git clone https://github.com/realogisosetsuna/antigravity-codex-autoresearch.git ~/auto_research
cd ~/auto_research
./install.sh
```
`./install.sh` 会自动完成：
- 按当前节点的真实路径渲染插件的 `mcp_config.json` 与 `hooks.json`；
- 将 `agy-research` 软链至 `~/.local/bin/agy-research`（确保 `~/.local/bin` 在 `PATH` 中），将安全配置软链至 `~/.codex/astra-{ro,code}.config.toml`；
- 执行 `agy plugin validate --strict`、`agy plugin install`、`agy plugin enable auto-research`；
- 运行 `scripts/self_check.py` 跑通全部本地协议与安全断言。

### 第 2 步（可选）：配置本机 24/7 独立代理（脱离笔记本 SSH 反向隧道）
若节点访问 Google / OpenAI 需要代理且已放置 `~/.local/bin/mihomo`：
```bash
# 隐藏输入订阅地址（不留命令历史，配置自动设为 0600 权限并注册 systemd 常驻服务）
python3 ~/auto_research/proxy/setup_local_mihomo.py setup --prompt-url
python3 ~/auto_research/proxy/setup_local_mihomo.py status
```

### 第 3 步（可选）：配置多节点集群拓扑
若仅在当前单机跑实验无需配置（`cluster_ctl.py` 会自动探测本机 GPU 与磁盘）；若需跨节点调度 GPU：
```bash
cp ~/auto_research/config/cluster.example.json ~/auto_research/config/cluster.local.json
# 按实际节点 IP、本地数据盘与只读保护目录修改 cluster.local.json（该文件已被 Git 忽略，不会误提交）
python3 ~/auto_research/scripts/cluster_ctl.py status
```

---

## 日常使用指南

### Astra 模型与档位

默认使用 `gpt-6.3-astra` 和 `ultra`。MCP 显式传递模型与档位，个人 Codex 默认值不影响此选择。直接使用 `codex -p astra-ro` 或 `codex -p astra-code` 时读取对应的独立配置。可通过 MCP 进程环境变量 `ASTRA_MODEL` 和 `ASTRA_REASONING_EFFORT` 覆盖默认值。

- **疑难诊断、结果分析、归因和独立复审**使用 `ultra`。使用 `astra_resume` 续接旧线程时，新一轮也显式指定 6.3 和所选档位。
- **可独立验收的多步任务**可显式传 `reasoning_effort="persistent"`，例如复现一个失败的 CPU 用例、修复并跑指定回归。写清尝试次数、预算和停止条件。此档自动后台运行，`timeout_sec` 默认及上限为 7200 秒，可缩短至 30 秒。普通档默认 2400 秒，上限 3600 秒。
- **等待和恢复**时保存返回的具体 `job_id`，通过 `astra_wait(job_id="<job_id>", wait_sec=600)` 取回结果。单次等待最多 3540 秒，预留 MCP 响应时间。并行时 `latest` 可能指向另一项工作。超时或取消时的部分文本不能作为验收结论。
- **更新已安装版本**可运行 `bash scripts/sync_plugin.sh`。已启动的 MCP 进程需要在空闲时重载（Antigravity 的 `/mcp` 中重启 Astra 服务），新会话直接加载新配置。

### 场景 A：直接把已有的调研 / 研究计划 Markdown 交给新会话自动建库开跑
1. 启动挂在 `tmux` 里的持久会话：
   ```bash
   agy-research -t ar_my_topic
   ```
2. 在会话中输入（先 `/plan` 对齐再 `/goal`，或直接 `/goal` 全自主推进）：
   ```text
   /plan 请阅读我的调研与计划文档 ~/notes/survey.md 和 ~/notes/plan.md，
   在 auto_research/projects/ 下初始化新课题（大文件目录软链到空间充足的 /mnt/data1/$USER），
   将原文档归档至 docs/ 并提炼出 RESEARCH_PLAN.md，巡检可用 GPU，
   调用 astra_consult (ultra) 联合审查实验方案与潜在数据泄漏风险后给出执行计划。
   ```
3. 确认方案后启动长程闭环：
   ```text
   /goal 将 RESEARCH_GOAL.json 设为 active=true, min_experiments=5 并绑定当前会话 ID，
   配合 Astra Ultra（核心模块用 astra_code 在 worktree 实现，长训练前用 astra_review 审计）自主推进实验直至达标。
   ```

### 场景 B：运行途中无侵入巡检与断连恢复
- **随时重连实时 TUI**：`agy-research -t ar_my_topic`（退出回后台按 `Ctrl+B` 松开再按 `D`）
- **外部终端查看实验台账**：
  ```bash
  python3 ~/auto_research/scripts/log_experiment.py --project-dir ~/auto_research/projects/<topic> --show
  state=$(PYTHONPATH="$HOME/auto_research/scripts" python3 -c 'from research_state import private_root; print(private_root())')
  ls -lt "$state/jobs" | head -n 10
  tail -n 20 "$state/logs/hooks.log"
  ```
- **意外中断接续**：`agy-research -P <topic> -t ar_my_topic -- -c` 恢复最近对话，或直接在新会话中指示读取 `projects/<topic>` 下的 `RESEARCH_PLAN.md`、`EXPERIMENTS.tsv` 与存活训练 PID 无损续跑。

## v2.4 协作记录

已绑定主控的活跃目标启用 codex_collaboration 后，记录实验和 Stop 检查会按目标、协议、台账摘要触发只读分析。分析只带最近 12 行的选定字段和上次决定，不能替代完整论文审查。新结果在任务运行期间合并到下一次触发。相同目标最多续接四轮，历史用量未知、超过有效容量七成或目标变化会新开分析线程。手动对话仍按调用参数管理。

    python3 scripts/research_cycle.py --project-dir "$P" --submit
    python3 scripts/research_cycle.py --project-dir "$P" --job-id "$JOB" --ack adapt --reason "$WHY"
    python3 scripts/context_report.py --project-dir "$P"

主控读完后记录 accept、adapt、reject 或 defer 和理由。已失败的批次显式 --retry 一次。派单状态不明时先查私有任务记录。分析无权提交训练、揭盲或合入代码。新算法实现和对应测试优先交给 astra_code 独立工作树，Carbon 负责检查差异并执行计划。

## v3.0 实验决策

先执行 `python3 scripts/hypothesis_ctl.py next-wave --project-dir "$P"`。两个探索工作流用相同逻辑，generate=false 只读。已批准队列只收获。consult 要求先读协作记录并给出决定。propose 或 challenge 才能 generate。等待独立任务完成再 collect。没有合格候选时收束。所有写操作传最新 --token 和必要的 --data JSON。

- reserve 接受 {"id":"候选ID"}。先核对数据、控制变量、最低实效、代价和放弃条件。保留候选不启动训练。
- verdict 接受 id、reason、verdict。infra 单列，validation 等待，engineer 最多两次。negative、inconclusive、advance、confirmed 需要 results 实验 ID 列表，登记时提供 --parent-id、--seed 和 --evidence-file。confirmed 另需 comparison 的 data、metric、stage、control、matched、guardrails_pass 和 effect。当前版本至少两个不同种子，主控负责核实对照和实效。abandon 结束当前分支。close 传 reason 停止发现。
- 目标版本内最多四轮，按主张和机制累计，改名无法重置全局上限。discovery_gpu_hours 可限制预计总成本。两次无信息检验后，独立质疑只允许收缩或一次区分性检验。调整研究目标时递增 goal_version，保留旧记录。

## v3.1 评审、归因与盲评记录

peer_review_rebuttal_loop.py 接收 project_dir、manuscript、experiments 实验 ID 数组和 round_idx。明确选择允许送审的稿件和原始结果。首次调用派出两个独立的 Astra 线程，分别检查方法和泛化。再次调用同一轮读取回执。稿件或证据改变后旧签核失效。第二轮要保留旧问题 ID、标明关闭证据。每个目标版本至多两轮。只将可能改变判断的证据缺口交给调度器评估。主控不能直接提交均分。

ablation_attribution_critic.py 接收 project_dir 和 claims 列表。每项填写 claim、factor、minimum、direction（higher 或 lower）及 pairs（每项为对照和处理实验 ID）。登记实验时用 --seed 和 --evidence-file runs/controls/ID.json，文件包含 exp_id、primary_metric（例如 wer=0.23）、value、dataset、order、budget、seed、evaluator、decoding、metric 和 factors 字典。每对仅允许一个因素不同。按独立种子差值计算保守的双侧 t 区间，依赖独立性及近似正态假设。缺失或混杂时输出不确定，交互效应需分别检查其他因素开关两种状态。

decision_replay.py 支持 freeze、answer、rate、report 加本地案例代号和输入 JSON。冻结前人工去掉隐含结论、可识别名称及封存材料。freeze 使用 objective、constraints、cutoff、observations（at、control、measurement）、reference、rubric，按序号截断。只把返回的盲包交给受评方。answer 输入 arm、choice、reason，可附消耗、墙钟和 GPU 小时。只把返回的匿名结果交给评分人。rate 用 id、rater 和 MEASURES 全部布尔项，report 传 id，至少两人评分后返回分歧。工具只做本地记录，无法判断自然语言是否暗含答案。

### 迁移操作

选台账没有写入的时点，保持现有任务和主会话。预览及应用使用相同参数。已有任务可用 --phase 指明当前阶段、--approved-queue 说明已批准工作、--evidence 多次指定可公开报告。台账导入只在末列能明确区分决策和备注时修复转义制表符，未知层级标记为 historical。

    python3 scripts/migrate_v3.py --project-dir "$P"
    python3 scripts/migrate_v3.py --project-dir "$P" --apply "$TOKEN"
    bash scripts/sync_plugin.sh
    python3 scripts/project_doctor.py --project-dir "$P" --record

在主会话的 /mcp 菜单仅重载空闲的 auto-research_astra。若有外部程序绕过登记脚本写入台账，可用 python3 scripts/watch_results.py --project-dir "$P" --install 安装单项目 systemd 用户路径监听。用 systemctl --user disable --now 加脚本输出的 .path 名停用。完成项目不安装。台账变化后的分析会消耗 Codex 额度，关闭自动协作前先核对待处理任务。

harvest 期间保持已有任务，禁止仅凭旧签核启动新探索。结果和结论写入指定报告后，确认剩余任务为零并登记当前 Astra 建议，再使用 hypothesis_ctl.py finish-queue --project-dir "$P" --token "$TOKEN" --data '{"outstanding":0,"reason":"实际结论及报告位置"}'。剩余任务和结论由主控依据实际证据核实。自动化不执行揭盲。任何迁移后产生的新记录都要先对账，禁止拿旧备份直接覆盖。
