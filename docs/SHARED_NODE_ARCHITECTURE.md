# Shared-Account HPC Migration, Isolation & Performance Design (`login01` + `an*` + Lustre)

本文档记录将 **Antigravity × Codex Auto Research Hub** 从“单人独占账号 + 直连多机 GPU 节点”迁移至当前 **示例双集群 超算多人共享账号（`labacct7`, `uid=20420`）+ Lustre 并行文件系统（`/DEMOFS/sharedpool`）+ Slurm 离线 GPU 计算节点（`gpu08` / `demo-gpu` / `ai`）** 的完整系统对比、隔离边界设计与性能优化实现。

---

## 1. 前后节点环境核心差异与根因剖析

| 维度 | 原节点环境（单人独享服务器集群） | 当前节点环境（`login01` 登录节点 + `an*` 计算节点） | 若直接照搬原系统的致命问题 |
| :--- | :--- | :--- | :--- |
| **账号与目录边界** | 每人独立 Unix UID 与独立 `$HOME` | **5+ 人共享同一 `uid=20420 (labacct7)`** 与 `/HOME/labgroup/labacct7`；个人空间隔离在 `/DEMOFS/.../hpcuser`（`hpcuser-agy` / `hpcuser-codex` 包裹） | 在普通登录 Shell 执行 `install.sh` 或 `agy-research` 会污染共享 `$HOME/.local/bin`、`~/.codex`、`~/.agents`，并调用共享 `~/.nvm/.../codex` 导致凭据与会话串号 |
| **常驻后台代理（脱离 SSH `-R`）** | `systemctl --user` 常驻 `ai-mihomo.service`（固定 `27890`/`29090` 端口） | `loginctl` 显示 **`Linger=no`**，`systemd --user` 指向共享 `/HOME/labacct7/.config/systemd/user` 且全员可见；同账号已有他人占用 `17890/17891`；当前 `18432` 为 SSH 反向隧道（笔记本休眠即断） | 写 `systemd --user` 违反隔离红线且会话退出可能停服；固定 `27890` 端口易与同账号成员冲突 |
| **持久化终端（`tmux`）** | 默认 `tmux`（`/tmp/tmux-<uid>/default`） | `/tmp/tmux-20420/default` 被同 UID 所有成员共享 | 他人执行 `tmux a` 会直接接管正在自动跑实验的 `auto` 会话，`tmux set-environment` 互相覆盖代理，`tmux kill-server` 直接团灭后台任务 |
| **文件系统与 Codex 延迟** | 本地 NVMe/SSD ext4 | 工作区位于 **Lustre `sharedpool`**（高带宽但元数据 `stat` 与小文件锁延迟高；SQLite WAL `mmap` 在 Lustre 上会触发 `SIGBUS`） | ① `codex-npm/bin/codex` 经 Node.js ESM 解析 Lustre `node_modules`，仅 `--version` 冷启动就耗费 **`4.29s`**；② 若直接套 `hpcuser-codex`，其 `hpcuser-codex-state.py` 每次启停都要在 Lustre 上全量备份 **`221 MB`** 的 `thread_history_1.sqlite`（单次调用额外阻塞 **`40–60s`** 并与交互式 TUI 抢锁） |
| **GPU 调度与计算节点网络** | 登录/工作节点自带 GPU 或全天候免排队直连 SSH + `/mnt/data*` 本地盘 | `login01` **无物理 GPU**；8× A800-80GB 位于 `gpu08` (`temp`, 限时 2h) 及 `demo-gpu`/`ai` 分区：**① 计算节点完全断网**（无法连外网或 `login01:18432`）；**② `pam_slurm_adopt` 限制仅在有 RUNNING 作业时允许 SSH**；**③ 计算节点 `/tmp` 仅为 `32G` loop 盘（剩 `11G`），而 `/dev/shm` 有 `504 GiB` 内存盘** | 原 `PreToolUse` 对 `sbatch` 返回 `force_ask` 会导致夜间无人值守每轮卡住；同 UID 下误跑 `scancel -u` 或按错 JobID 会误杀同门训练；计算节点未开 `HF_HUB_OFFLINE=1` 会重试卡死，写 `/tmp` 会撑爆 `gpu08` 共享 loop 盘 |

---

## 2. 针对当前节点的六层隔离与高性能架构设计

```mermaid
flowchart TB
    subgraph LN["登录编排节点 login01 (32C / 251GiB RAM / 外网可达)"]
        P["24/7 用户态 Mihomo Supervisor<br/>127.0.0.1:28432 (JP 1x Sticky)<br/>配置与日志全在 hpcuser/.isolated-agy/mihomo"]
        T["隔离 Tmux Server (tmux -L hpcuser_ar)<br/>独立 config/tmux.conf，零触碰 default"]
        C["hpcuser-agy -> Gemini 4 Carbon 主控<br/>HOME=hpcuser/.isolated-agy/home"]
        M["codex_astra_mcp.py (Stdio MCP)<br/>直调本地缓存原生 Rust codex (14ms)<br/>独立 /var/tmp SQLite + 共享 auth.json"]
        G["pre_tool_guard.py + stop_goal_gate.py<br/>硬拦截越界写 / scancel -u / pkill -u / tmux kill-server"]
        K["cluster_ctl.py (Slurm + 活跃节点 SSH)<br/>自动区分 hpcuser 作业 vs 同账号他人作业"]
    end

    subgraph LUSTRE["共享 Lustre 并行存储 (/DEMOFS/sharedpool/labgroup/labacct6/hpcuser, 1.4PB 可用)"]
        B["实验记忆总线 & 代码库<br/>projects/&lt;topic&gt;/ (RESEARCH_PLAN / GOAL / EXPERIMENTS.tsv)"]
        HF["预下载模型与数据集缓存<br/>hpcuser/.cache/huggingface & hpcuser/models"]
    end

    subgraph AN["Slurm 离线 GPU 计算节点 (gpu08 / demo-gpu / ai, 8× A800-80GB)"]
        SHM["/dev/shm/hpcuser_${SLURM_JOB_ID} (504GiB RAM-Disk)<br/>TMPDIR / Triton / TorchInductor 高速缓存 + EXIT trap 自动清理"]
        JOB["Slurm 训练/评测作业 (HF_HUB_OFFLINE=1)<br/>USR1@300 预超时落盘 + afterany 2h 自动续跑链"]
    end

    P --> C
    P --> M
    T --> C
    C <--> M
    C --> G
    C --> K
    C <--> B
    M <--> B
    K -->|"sbatch / squeue / 归属校验 scancel"| JOB
    K -->|"pam_slurm_adopt 实时 GPU 探针"| AN
    JOB <--> B
    JOB --> HF
    JOB <--> SHM
```

### 关键工程实现细节
1. **统一隔离配置引擎（[`scripts/ar_config.py`](../scripts/ar_config.py)）**：
   - 自动识别 `hpcuser` 隔离环境（即使在普通共享 Shell 下 `$HOME=/HOME/labgroup/labacct7` 运行 `./install.sh` 或 `agy-research`，也强制锚定 `WORKSPACE_ROOT=/DEMOFS/sharedpool/labgroup/labacct6/hpcuser`、`AGY_HOME=.../.isolated-agy/home`、`PERSONAL_BIN_DIR=.../hpcuser/bin`、`CODEX_HOME=.../hpcuser/.codex`），**绝不向共享 `$HOME` 写入任何字节**。
2. **Codex MCP 极速无锁通道（[`mcp/codex_astra_mcp.py`](../mcp/codex_astra_mcp.py)）**：
   - **200× 启动加速**：绕开 Lustre 上耗时 `4.29s` 的 Node.js ESM 包装层（`codex.js`），直接定位原生静态 musl Rust 二进制并自动缓存至节点本地 ext4（`/var/tmp/hpcuser-ar-20420-<ns>/bin/codex`），启动耗时降至 **`<20ms`**。
   - **消除 `40–60s` SQLite 快照阻塞与 `SIGBUS`**：保留 `CODEX_HOME=hpcuser/.codex` 以与交互式 `hpcuser-codex` 共享同一把 `auth.json` + `auth.json.lock`（防止 OAuth Refresh Token 轮换互相失效），同时通过 `--no-daemon -c sqlite_home="/var/tmp/hpcuser-ar-20420-<ns>/codex-sqlite" -c features.apps=false` 为 Auto-Research 分配独立的本地高速 SQLite 库——既避免 Lustre `SIGBUS`，又彻底绕开交互式 `221 MB` 历史库备份锁竞争，且完整支持 `astra_resume(thread_id)`。
   - **长时推理零超时截断与 `astra_wait` 无损恢复（v1.3.1）**：在 `mcp_config.json` 中显式配置 `"timeoutSeconds": 3600` 解除客户端默认 `180s` 截断；服务端升级为多线程并发流式 JSONL Runner，按推理强度设定最低超时保护（`ultra >= 1800s`、默认 `2400s`），每 15 秒推送 `notifications/progress` 心跳与 `.running.json` 实时快照，并新增 `background=true` 异步启动与 `astra_wait(job_id)` 轮询/磁盘审计恢复机制。
3. **无 `systemd` 依赖的 24/7 用户态 Mihomo 守护（[`proxy/setup_local_mihomo.py`](../proxy/setup_local_mihomo.py)）**：
   - 采用 `setsid` + `fcntl.flock` 自愈守护进程（`daemon_mode: "supervisor"`），二进制私有化至 `hpcuser/bin/mihomo`（`0700`），配置与日志严格保存在 `hpcuser/.isolated-agy/mihomo`（`0700`/`0600`），默认监听独立端口 `127.0.0.1:28432`（控制口 `28433`）；
   - **适配超算登录节点防火墙拓扑与订阅源私有防封 DNS 同步（`#HPC-GATEWAY` + `sync-dns`）**：由于 `login01` 禁用了公网直连 TCP 与外部 UDP DNS，自动配置 `HPC-GATEWAY`（`http://192.0.2.80:3128`）上游 HTTP CONNECT 级联（`dialer-proxy: "HPC-GATEWAY"`），并从 `providers/main_sub.yaml` 自动继承 `hosts:` 与私有 `dns.nameserver-policy:`（如 `+.provider.invalid: tcp://<hash>.resolver.invalid:8080#HPC-GATEWAY`），守护进程内置每 15 分钟自动执行 `sync-dns` 热重载，彻底根治机场轮换隐藏入口域名导致的解析断连，同时锁定日本 `1x` IEPL 出口避免区域报错（`User location is not supported`）。
4. **独立 `tmux` 服务器（[`bin/agy-research`](../bin/agy-research) + [`config/tmux.conf`](../config/tmux.conf)）**：
   - 固定使用 `tmux -L hpcuser_ar -f config/tmux.conf` 并通过 `hpcuser-agy --hpcuser-cwd` 启动会话，与共享 `/tmp/tmux-20420/default` 及共享 `~/.tmux.conf` 彻底物理隔离。
5. **共享账号安全的 Slurm + 内存盘控制器（[`scripts/cluster_ctl.py`](../scripts/cluster_ctl.py)）**：
   - `status` 自动过滤并区分 `hpcuser` 自己的作业与同 UID 其他成员作业，并对当前已分配 RUNNING 作业的计算节点（如 `gpu08`）自动通过隔离 SSH 采集实时 `nvidia-smi` 与 `/dev/shm` 状态；
   - `slurm-submit` 自动注入 `hpcuser_ar_` 前缀、隔离缓存目录、`HF_HUB_OFFLINE=1`、`/dev/shm/hpcuser_${SLURM_JOB_ID}` 高速编译器/临时文件缓存（带 `trap EXIT` 清理，保护计算节点仅剩 `11G` 的 `/tmp` loop 盘并卸载 Lustre MDS 元数据风暴），支持 `--signal=B:USR1@300` 与 `--dependency=afterany:<id>` 实现 `gpu08` 2 小时队列无缝接力训练；
   - `slurm-cancel` 强制调用 `scontrol show job` 校验 `JobName` 与 `WorkDir` 归属，严禁取消非 `hpcuser` 作业。
6. **多租户确定性安全护栏（[`hooks/pre_tool_guard.py`](../hooks/pre_tool_guard.py)）**：
   - 硬拦截（`deny`）一切越出 `/DEMOFS/.../hpcuser` 的文件修改/删除、`scancel -u`、`pkill -u`、`killall`、未加 `-L hpcuser` 的 `tmux kill-server`、共享 `systemctl --user` 变更及凭据回显；在 `cluster.local.json` 中对归属 `hpcuser` 的非交互 `sbatch` 放行（`allow`），实现真正 24/7 无人值守闭环。
