# Agent Handoff & Shared-HPC Bootstrap Guide (`antigravity-codex-autoresearch`)

> **面向当前节点（`login01` 多人共享账号隔离环境）及任意新节点上的 Antigravity 会话（Agent）**：
> 本仓库包含完整的 **Antigravity (Gemini 4 Carbon) × OpenAI Codex (GPT-6.3-Astra `ultra`) Auto Research v2.0.1 自治科研系统**，原生支持**多人共享账号零泄漏隔离**、**无 `systemd` 用户态 24/7 Mihomo 常驻代理**、**Lustre 本地 SQLite 加速**与 **Slurm 离线 GPU 节点调度**。

---

## 1. 标准部署与自检步骤（幂等安全）

无论当前 Shell 的 `$HOME` 是共享目录（如 `/HOME/labgroup/labacct7`）还是隔离目录（`hpcuser/.isolated-agy/home`），直接运行：
```bash
cd /DEMOFS/sharedpool/labgroup/labacct6/hpcuser/antigravity-codex-autoresearch
bash ./install.sh
```
`./install.sh` 会自动完成：
1. 若检测到 `hpcuser` 隔离目录且尚未创建 `config/cluster.local.json`，自动从 `config/cluster.shared_hpc.example.json` 生成当前节点的隔离与 Slurm 拓扑配置（权限 `0600`）；
2. 将 `agy-research` / `hpcuser-agy-research` 软链至 `hpcuser/bin/`，将 `astra-{ro,code}.config.toml` 软链至 `hpcuser/.codex/`，并将 `mihomo` 二进制私有化至 `hpcuser/bin/mihomo`（**绝不写入共享 `$HOME`**）；
3. 渲染插件 `mcp_config.json` 与 `hooks.json`，非破坏式合并 `plugins.json`，并通过 `hpcuser-agy` 安装启用 `auto-research` 插件；
4. 运行 `python3 scripts/self_check.py` 执行全部隔离边界、MCP 协议、多租户安全护栏与 Slurm 脚本生成回归断言。

---

## 2. 24/7 本机独立代理启用（彻底摆脱 SSH `-R` 断连）

```bash
HUB="/DEMOFS/sharedpool/labgroup/labacct6/hpcuser/antigravity-codex-autoresearch"

# 隐藏输入订阅链接启动用户态自愈守护进程（默认监听 127.0.0.1:28432，配置位于 hpcuser/.isolated-agy/mihomo）
python3 "$HUB/proxy/setup_local_mihomo.py" setup --prompt-url

# 检查守护进程 PID、锁定出口节点与 AI API 连通性（内置每 15 分钟 sync-dns 自动同步订阅源私有 DNS）
python3 "$HUB/proxy/setup_local_mihomo.py" status
python3 "$HUB/proxy/setup_local_mihomo.py" sync-dns
```

---

## 3. 启动长程自治科研任务标准流程

1. 使用隔离 `tmux` 服务（`tmux -L hpcuser_ar`）启动持久会话：
   ```bash
   /DEMOFS/sharedpool/labgroup/labacct6/hpcuser/bin/agy-research -t ar_<topic>
   ```
2. 初始化课题并推进闭环：
   - 调用 `bash scripts/init_experiment.sh <topic> "<研究目标>"` 创建独立 Git 实验库与共享记忆总线；
   - 在 `login01` 登录节点提前将 HuggingFace 模型与数据集缓存至共享 Lustre（计算节点离线运行 `HF_HUB_OFFLINE=1`）；
   - 核心模块通过 `astra_code`（`use_worktree: true`）实现，多卡或长时 Slurm 作业前调用 `astra_review` 独立审查（已启用 `timeoutSeconds: 3600` 与 `ultra >= 1800s` 超时下限；预计 >5 分钟的复杂 `ultra` 审查可传 `background: true` 并用 `astra_wait` 轮询/恢复，按具体任务 ID 取回结果）；
   - 使用 `python3 scripts/cluster_ctl.py slurm-submit` 提交带 `/dev/shm` 内存盘加速与 `USR1` 预超时信号的 Slurm 作业，并通过 `schedule` + `slurm-check` 异步巡检；
   - 每轮实验真实完成后使用 `python3 scripts/log_experiment.py` 记入 `EXPERIMENTS.tsv`。


## 4. 升级和交接

- 更新本地隔离版后运行 `bash scripts/sync_plugin.sh` 和 `python3 scripts/self_check.py`。保持 `hpcuser-agy`、私有 tmux、Codex 独立 SQLite 和原有代理配置。新服务注册名为 `astra`，已有服务在取回所有异步任务后再用 `/mcp` 重载。四个入口默认 `gpt-6.3-astra` + `ultra`，显式选择 `persistent` 时立即返回 `job_id`，最多运行 7200 秒。
- 遵循 [ScientistTwo 课题操作说明](plugins/auto-research/skills/auto-research/SKILL.md)。先锁定基线评测协议，再配对演化候选和新种子做子集快筛，晋级全量并做消融、跨模型评审和完整性审计。开关由项目的 `quality_gates` 决定。
- 已有项目先用 `migrate_project_v2.py --dry-run --project-dir "$project_dir"` 检查历史。保留在写的旧台账与目标。论文阶段另见 [paper-orchestra](plugins/auto-research/skills/paper-orchestra/SKILL.md)。

## 5. 双版本维护

通用版在 `main`，多人共享账号的隔离版在 `shared-hpc`。比较时用最新的 `origin/main`。重点核对模型与推理档位、MCP 参数、插件版本、课题模板、工作流和测试。保留隔离版在 HOME、SQLite、代理、tmux、作业归属检查和存储路径上的差异。

维护机可配置仓库私有的 Git 过滤器与发布钩子。启用后，完成提交或成功执行插件同步时会检查可发布文件并推送到 `shared-hpc`，随后复核远端提交号。使用 `git hpc-sync check` 查看差异，`git hpc-sync push` 重试已有提交。普通克隆只含示例，不携带这些本机设置或任何发布凭据。

新文件需核对内容和路径，尤其是配置、测试样本、日志与实验产物。只发布具备复用价值的源文件和脱敏模板。遇到远端分叉，先查看双方提交并完成兼容性验证。不得用强制推送解决冲突。
