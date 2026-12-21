# 交接与维护

[返回首页](README.md) · [实验调度](docs/experiments.md) · [Codex 任务恢复](docs/astra.md#找回任务)

## 接手运行中的项目与主控会话代际交接（v3.8）

### 1. 日常断线重连（同一代会话未过长）

1. 执行 `hostname` 和 `tmux list-sessions` 确认节点及主会话。若会话还在，用 `tmux attach-session -t ar_demo` 连接。`agy-research -t` 遇到不存在的会话名会新建会话，先核实名称。
2. 核对项目根目录、`RESEARCH_GOAL.json` 的 `conversation_id`、`session_generation`、`goal_version`、当前阶段和批准队列。后台 GPU 训练（`job_runtime.py`）与 Codex Astra 任务（`astra_runtime.py`）均由独立守护进程监管，连接中断或更换主控会话**不会停止在途训练**。
3. 在系统仓库根目录执行[只读巡检](README.md#查看当前状态)及上下文健康度检查：

```bash
P="$PWD/projects/demo"
python3 scripts/project_doctor.py --project-dir "$P"
python3 scripts/session_handoff.py status --project-dir "$P"
```

### 2. 主控会话代际交接（仅在 `/goal` 长跑达阈值或手动指定时触发，全程默认中文）

为避免频繁换代造成溯源碎片化，**常规交互会话（未启用 `/goal`）绝不会自动换代**；自动换代仅在以下条件**同时满足**时才允许触发：
1. 当前会话已明确开启 **`/goal` 长期无人值守模式**（或在 `RESEARCH_GOAL.json` 中显式设置 `"unattended_goal_mode": true` / `"auto_handoff_mb"`）；
2. 当前代际**至少已连续运行满 `12 小时` 冷却期**（除非轨迹体积突破 `220 MB` 紧急上限）；
3. 真实上下文进入红线区（JSONL 轨迹 `≥ 140 MB`、JSONL 步数 `≥ 6,500 步`、或连续 3 轮模型实时上下文 `≥ 820,000 tokens`）。

所有交接胶囊 `HANDOFF_CURRENT.md`、新一代冷启动引导词与会话归档标题（`[第N代-已归档]` / `[第N+1代-当前主控]`）均**原生使用中文**，确保新一代会话开局即默认使用中文汇报交互：

- **方式 A1：用户手动要求会话内立即自我交接（需显式加 `--manual`）**
  在 `tmux` 会话（如 `ar-conpt`）里当您本人希望立即换代时，让主控执行带 `--manual` 的 `rotate-tmux`：
  ```bash
  python3 scripts/session_handoff.py rotate-tmux --manual --project-dir "$P" \
    --tmux-session ar_demo \
    --memo "刚完成 P1 验证，后台 GPU 0,1 正在跑 exp427，接班后等待收割并更新双轨报告" \
    --next-action "检查 exp427 产物并登记 EXPERIMENTS.tsv"
  ```

- **方式 A2：从外部终端一键 `tmux` 原地换代**
  ```bash
  agy-research --handoff -P demo -t ar_demo
  ```

- **方式 B：`/goal` 长期无人值守达阈值自动换代**
  当您通过 `/goal ...` 启动跨天无人值守长跑后，系统在跑满 `12 小时` 且触达红线时才会提示主控在干净检查点执行不带 `--manual` 的 `rotate-tmux`（`tmux` 内）或 `auto-relay`（后台 API），新会话会自动继承 `/goal` 模式与中文交互规范继续推进；8–12 小时以内的单夜任务将全程保持在同一会话内，不再拆分多代。

- **旧会话已退出后的直接接管与历代原始对话检索**
  - 若原会话已被 `/exit` 关闭，在新会话中执行 `python3 scripts/session_handoff.py takeover --project-dir "$P"` 即可一步重建 `HANDOFF_CURRENT.md` 并接管租约。
  - 若新会话需查证前几代原始逐字对话中的细节，无需加载数百 MB 历史，直接按需检索：
    ```bash
    python3 scripts/session_handoff.py search-history --project-dir "$P" --query "关键术语或实验号"
    ```

私有状态默认在 `~/.local/state/auto-research/` 下，按系统仓库及项目绝对路径区分；历代交接快照保存在项目的 `runs/handoffs/` 下。日志、回执和交接摘要可能包含未发表结果，已默认从 Git 提交中排除。

## 安装到新节点

使用[首页安装步骤](README.md#快速开始)。已有源码包时进入解压后的仓库根目录运行 `bash install.sh` 即可。离线包仍需本机提供两个 CLI，调用模型时需要可用的认证和网络。

- 安装器会重写 `~/.agents/plugins.json`，更新 `~/.local/bin/agy-research` 和 `~/.codex/astra-{ro,code}.config.toml` 的链接。有其他插件或自定义配置时先备份，安装后合并需要保留的条目。三个窗口配置只在同名文件不存在时创建。
- 本机需将 `~/.local/bin` 加入 `PATH`。安装器会渲染本机绝对路径。检测到 `agy` 时安装插件，两端 CLI 均可用时运行自检。用 `agy plugin list` 确认 `auto-research` 已启用。
- 集群配置可参考[节点与存储说明](plugins/auto-research/skills/auto-research/references/cluster_gpu_storage.md)。新建项目时可在初始化命令后追加 `--data-disk /mnt/data1/$USER`，将 `data/`、`runs/` 和 `checkpoints/` 链接到已核实的本地盘。
- 如需本机代理，准备好 Mihomo 和用户级 systemd 后运行 `python3 proxy/setup_local_mihomo.py setup --prompt-url`，或使用 `setup --import-yaml "$FILE"` 导入本地配置。用 `python3 proxy/setup_local_mihomo.py status` 巡检。不要将订阅链接写进命令行或仓库。

## 更新插件

在系统仓库根目录先检查本地改动。以下命令用于已有 Git 安装。

```bash
git status --short
git pull --ff-only
bash scripts/sync_plugin.sh
agy plugin list
```

[插件同步脚本](scripts/sync_plugin.sh) 会重新渲染、校验、安装并启用插件。不要手改生成的 `hooks.json` 或 `mcp_config.json`。在原会话的 `/mcp` 菜单中选中空闲的 `auto-research_astra` 并执行 `Restart`，再用 `astra_cycle` 返回的 `release` 核实服务版本。重载 MCP 只验证服务端。已打开会话中的规则和技能可能仍有缓存。

维护者可执行 `python3 -m unittest discover -s tests -v` 和 `python3 scripts/self_check.py`。前者使用离线测试，后者还检查本机 CLI、插件与项目生命周期。

## 导入旧项目

当前调度统一使用 `enforce`。旧的 `research.local.json` 不再改变调度策略。只有旧控制文件或 10 列台账需要导入。先确认没有进程正在写台账、目标和假设树。

```bash
P="$PWD/projects/demo"
python3 scripts/migrate_v3.py --project-dir "$P"
```

如有在途计划，预览时就加入 `--phase`、`--approved-queue`，并用一个或多个 `--evidence docs/报告.md` 指定允许读取的结论文件。检查项目、行数、修复行、归档项和摘要。返回 `current` 时无需再次迁移。

确认预览后，把输出的 `token` 存入 `TOKEN`，使用完全相同的参数再加 `--apply "$TOKEN"`。输入变化会使旧令牌失效。迁移器先备份并在副本试恢复，再更新台账、假设树和目标。保留输出里的 `backup` 路径，核对唯一实验数、原会话 ID、完成状态和[调度动作](docs/experiments.md#读懂下一步)。迁移后若已有新记录，须逐项对账，不能用旧快照直接覆盖。
