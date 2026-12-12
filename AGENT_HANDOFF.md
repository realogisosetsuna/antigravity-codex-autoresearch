# 交接与维护

[返回首页](README.md) · [实验调度](docs/experiments.md) · [Codex 任务恢复](docs/astra.md#找回任务)

## 接手运行中的项目

1. 在登录节点先读工作区的 `docs/USER_LONG_TERM_STANDING_ORDERS.md`，核实节点、工作目录和主会话。在系统仓库根目录执行下列查询，把 `demo` 换成实际课题名。外部实验目录可直接将 `P` 设置为隔离工作区内的绝对路径。

```bash
hostname
tmux -L hpcuser_ar list-sessions
P="$PWD/projects/demo"
python3 scripts/project_doctor.py --project-dir "$P"
python3 scripts/watch_results.py --project-dir "$P" --status
```

2. 主会话仍在时用 `tmux -L hpcuser_ar attach-session -t ar_demo` 重连。若主控已退出，核对 `RESEARCH_GOAL.json` 中的 `conversation_id` 后用 `bin/agy-research -P "$P" -r "$CID" -t ar_demo` 恢复原对话。启动前先把 `CID` 设为该项目原主控的会话 ID，检查私有 tmux 服务里的同名会话。保留现有 ID、定时检查、已批准队列和在途作业。
3. 确认项目已使用当前控制格式。旧课题先看[导入旧项目](#导入旧项目)。核对 `goal_version` 和当前阶段，执行[状态查询](README.md#查看当前状态)，在主会话用 `astra_cycle` 收取建议。`harvest` 只收已批准的工作，`wait` 先补齐验证。断线后按[集群流程](plugins/auto-research/skills/auto-research/references/cluster_gpu_storage.md)核对原集群、作业和产物，避免重复投递。
4. 交接时可运行 `python3 scripts/project_doctor.py --project-dir "$P" --record`。输出的 `private_state` 指向私有的 `HANDOFF.md`、`status.json` 和目标历史。记录节点、工作目录、作业 ID、PID、预期产物和下次检查。需要记录其他判断时，可加 `--decision hold --reason "missing control" --next-test "matched budget" --budget "2 GPU hours"`。每批 Astra 分析仍须用实际任务 ID 登记判断。

隔离模式默认在工作区的 `.local/state/auto-research/` 按系统仓库和项目绝对路径组织私有状态。更换节点、目录或 `AR_STATE_HOME` 后先核实原记录。回执、交接摘要和备份可能包含未发表成果，请勿提交到系统仓库。

## 安装到新节点

**先核对 Codex 权限。** 本分支从备份恢复时默认开启全权限，包括启用隔离目录的安装。多人共用账号时，首次启动前在系统仓库的 `config/autonomy.local.json` 写入 `{"full_access":false}`。删除该文件会恢复全权限。详见[权限说明](docs/astra.md#无人值守权限)。

共用账号须先配置个人工作区、独立 HOME、两个 CLI 和个人包装器，核对[隔离配置示例](config/cluster.shared_hpc.example.json)与[共享节点架构](docs/SHARED_NODE_ARCHITECTURE.md)。公开示例中的目录、账号、节点、端口、网关和包装器名称需替换为本站值。在 `login01`，使用 `hpcuser-agy`、`hpcuser-codex` 和隔离的 `tmux -L hpcuser_ar`。不要将配置、缓存、凭据或启动器写到共享 HOME。已有同名启动器或权限配置时先备份。维护机需同时注意[发布钩子](#双版本维护)。

```bash
WS=/DEMOFS/sharedpool/labgroup/labacct6/hpcuser
cd "$WS/antigravity-codex-autoresearch"
python3 scripts/ar_config.py --json
# 确认 isolated_mode 为 true，工作区、个人 HOME、CLI 路径与 tmux 服务均正确
bash install.sh
"$WS/bin/hpcuser-agy" plugin list
"$WS/bin/agy-research" --doctor
```

安装器识别本站标记时会补建缺失的 `config/cluster.local.json`（0600），更新个人 `bin/` 下的 `agy-research` 和 `hpcuser-agy-research` 软链，以及隔离 Codex 目录下的 `astra-{ro,code}.config.toml` 链接。三个可选窗口配置只在同名文件或链接不存在时创建。安装器渲染本机绝对路径，合并插件清单，检测到包装器时通过隔离 HOME 安装插件。两端 CLI 均可用时运行自检。离线源码包仍需提前安装两个 CLI，模型请求需要登录节点上的有效认证和网络。

### 代理和存储

- 个人 Mihomo 使用 `setsid` 和文件锁运行，独立于共享 `systemd --user`。安装器有可用二进制时会将它放入个人 `bin/`。使用 `python3 proxy/setup_local_mihomo.py setup --prompt-url` 隐藏输入订阅，或使用 `setup --import-yaml "$FILE"` 导入个人配置。禁止将订阅链接放入命令参数或仓库。
- 本站配置位于 `hpcuser/.isolated-agy/mihomo`，代理默认监听 `127.0.0.1:28432`，守护进程每 15 分钟同步私有 DNS。用 `python3 proxy/setup_local_mihomo.py status` 巡检，必要时运行 `sync-dns`。本地代理不可用时可回退到个人隧道 `127.0.0.1:18432`。
- 保留 MCP 的原生 Codex、`--no-daemon`、独立节点 SQLite 和隔离临时目录。登录节点预取模型和依赖，在共享 Lustre 上存储项目与产物。仅在确有独立数据盘且目标属于允许路径时使用初始化选项 `--data-disk`。

## 更新插件

先用 `git status --short` 检查本机改动，按[双版本维护](#双版本维护)合并上游更新。下面的同步命令可能触发维护机的发布钩子。

```bash
python3 -m unittest discover -s tests -v
python3 scripts/self_check.py
bash scripts/sync_plugin.sh
../bin/hpcuser-agy plugin list
```

[同步脚本](scripts/sync_plugin.sh) 会重新渲染、校验、安装并启用插件。不要手改生成的 `hooks.json` 或 `mcp_config.json`。保存后台任务 ID，在原会话的 `/mcp` 菜单中选中空闲的 `auto-research_astra` 并执行 `Restart`。从课题根目录启动的主控可通过 `astra_cycle` 返回的 `release` 核实版本。重连 tmux 不会重载 Python 服务，已打开会话中的规则和技能也可能仍有缓存。

## 导入旧项目

当前调度统一使用 `enforce`，旧的 `research.local.json` 不再切换调度策略。控制文件或 10 列台账需要升级时，先确认没有进程在写台账、目标和假设树。保留活跃计算作业。

```bash
P="$PWD/projects/demo"
python3 scripts/migrate_v3.py --project-dir "$P"
```

- 预览时可带 `--phase`、`--approved-queue` 描述在途计划，并重复 `--evidence docs/报告.md` 指定允许读取的结论文件。如需收齐已批准队列，指定实际的报告文件。
- 有原始台账且缺失目标文件时，在隔离工作区另备私有 JSON，通过 `--bootstrap-goal "$GOAL_JSON"` 传入。指定真实的 `objective`、原主控的 `conversation_id` 和所需验收条件。若指定 `project`，须匹配课题目录名。首次目标保留 `completed=false`，确认绑定前使用 `active=false`。保留原始台账，不要预先往项目根目录另写目标或用软链替代。
- 检查项目、控制文件位置、行数、修复行、归档项和摘要。返回 `current` 时无需再次迁移。确认后将 `token` 保存为 `TOKEN`，使用相同参数再加 `--apply "$TOKEN"`。相关输入变化后请重新预览。
- 迁移器先备份并在副本试恢复，随后更新台账、假设树和目标，启用 `codex_collaboration`。保存输出里的 `backup` 路径，核对唯一实验数、会话 ID、完成状态、队列和[调度动作](docs/experiments.md#读懂下一步)。历史台账缺少可信阶段的记录不能直接算作全量胜者。若迁移后已有新记录，须逐项对账，不能用旧快照直接覆盖。

## 双版本维护

通用版在 `main`，多人共享账号的隔离版在 `shared-hpc`。比较时用最新的 `origin/main`。重点核对模型与推理档位、MCP 参数、插件版本、课题模板、工作流和测试。保留隔离版在 HOME、SQLite、代理、tmux、作业归属检查和存储路径上的差异。

维护机可配置仓库私有的 Git 过滤器与发布钩子。启用后，完成提交或成功执行插件同步时会检查可发布文件并推送到 `shared-hpc`，随后复核远端提交号。更新前后运行 `git hpc-sync check`，核对 `.git/hpc-sync/comparison.txt` 和 `.git/hpc-sync/config.diff`。通过 `git hpc-sync include <路径>` 纳入已检查的新文件，审阅 `git diff --cached`，仅修改源码时可用 `git hpc-sync publish` 检查、提交和发布。完成后复查 `git status -sb` 与 `git ls-remote --heads origin refs/heads/shared-hpc`。推送失败时保留本地提交，排查认证和分叉后用 `git hpc-sync push` 重试。普通克隆只含示例，不携带这些本机设置或任何发布凭据。

新文件需核对内容和路径，尤其是配置、测试样本、日志与实验产物。只发布具备复用价值的源文件和脱敏模板。遇到远端分叉，先查看双方提交并完成兼容性验证。不得用强制推送解决冲突。

## 从研究中枢接管已运行的课题

若项目禁止在根目录放目标和假设树，迁移前在课题下建立私有目录 `state/auto-research/`。该目录存在时，系统从中读写 `RESEARCH_GOAL.json` 和 `HYPOTHESIS_TREE.json`。台账和评测锁仍在项目根目录。不得混用两套位置，也不要用软链接替代。仅导入历史台账并指定了在途队列时，`awaiting_evidence` 表示等待新增结果，首次导入不会自动调用模型。

从中枢用 `agy --conversation` 恢复的会话，可在确认目标内原有会话 ID 后执行以下命令。会话映射只写入隔离私有目录。Stop 和 MCP 都校验原会话的身份，切换额度和重连服务会沿用该绑定。工作目录为课题根目录的会话仍可直接使用。

```bash
python3 scripts/project_doctor.py --project-dir "$P" --bind-session "$CONVERSATION_ID" --record
python3 scripts/watch_results.py --project-dir "$P" --install
python3 scripts/watch_results.py --project-dir "$P" --status
```

对有正式收尾回执的在途队列，可以在目标中声明 `queue_completion`。例如，`{"experiment_id":"round_final","receipts":[{"file":"state/done.json","equals":{"status":"complete"}}]}` 要求当前目标下存在这一条唯一实验记录和匹配的完成回执。在 `finish-queue` 前使用 `log_experiment.py` 登记该实验和证据，核对台账与当前 Astra 决定。禁止从预览结果推断完成。
