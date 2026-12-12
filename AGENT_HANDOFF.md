# 交接与维护

[返回首页](README.md) · [实验调度](docs/experiments.md) · [Codex 任务恢复](docs/astra.md#找回任务)

## 接手运行中的项目

1. 执行 `hostname` 和 `tmux list-sessions` 确认节点及主会话。若会话还在，用 `tmux attach-session -t ar_demo` 连接。`agy-research -t` 遇到不存在的会话名会新建会话，先核实名称。
2. 核对项目根目录、`RESEARCH_GOAL.json` 的 `conversation_id`、`goal_version`、当前阶段和批准队列。连接中断不代表训练已停止。原会话已退出时，恢复绑定的对话，避免覆盖原 ID 或重复提交。
3. 在系统仓库根目录执行[只读巡检](README.md#查看当前状态)。在主会话调用 `astra_cycle`，检查未收回执和最近决定。`harvest` 只处理已批准的队列，`wait` 先核对验证任务。
4. 交接前按需执行以下命令。`--record` 会写入私有目录中的 `HANDOFF.md` 和 `status.json`，输出的 `private_state` 给出实际路径。交接时保留项目、节点、工作目录、作业 ID、PID 和预期产物。

```bash
P="$PWD/projects/demo"
python3 scripts/project_doctor.py --project-dir "$P" --record
```

私有状态默认在 `~/.local/state/auto-research/` 下，按系统仓库及项目绝对路径区分。更换节点或目录后，先核对原路径和私有状态再恢复。日志、回执和交接摘要可能包含未发表结果，不要提交到系统仓库。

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
