# 节点、显卡与存储

在课题根目录操作。从隔离启动器取得 `AUTO_RESEARCH_HOME`，先核对主机、`scheduler_mode`、存储和任务归属。可用 `AUTO_RESEARCH_CLUSTER_CONFIG` 指定个人配置。推荐列表不会分配显卡。

```bash
hostname
HUB="$AUTO_RESEARCH_HOME"
P="$PWD"
python3 "$HUB/scripts/cluster_ctl.py" status
python3 "$HUB/scripts/cluster_ctl.py" recommend-gpus --count 1 --min-free-gb 50
```

## 共享账号的双 Slurm 集群

在 `login01` 先读 `$HUB/../docs/USER_LONG_TERM_STANDING_ORDERS.md` 和 `$HUB/../docs/SINGLE_ACCOUNT_DUAL_SLURM_GUIDE.md`。同一账号可以调度两套集群，作业 ID 和配额互相独立。以长期指令中的实际授权、占卡上限和在途作业为准，不得因队列还有空位而扩卡。

- **DemoCluster-A** 使用默认 `/usr/bin` 环境，`MaxSubmit=10`。在 `temp/gpu08` 或 `ai` 使用 `--exclusive` 整机申请，禁止 `--gres` 和 `-G`。每个 `temp` 作业最多两小时，使用不含 `hpcuser` 的中性任务名。始终维持已有节点续接保卡链，严禁释放任何已占到的 Slurm 作业。
- **DemoCluster-I** 使用 `ai`，`MaxSubmit=5`。所有查询、提交和轮询都用 `(source /usr/local/slurm.secondary/env.sh && ...)` 包裹。必须传 `--gres=gpu:a800:<N>`，并以长生命周期占位作业持有分配、用 `srun --overlap --jobid=<ID>` 挂载内层 GPU 任务；跨课题腾换算力时只清空内层业务子进程并移交存活 `JobID`，严禁取消外层 Slurm 作业。按卡切分时省略 `--exclusive` 和 `--gpus`，不要用物理卡号覆盖 cgroup 设置的 `CUDA_VISIBLE_DEVICES`。私有队列只显示部分作业，用节点 `CfgTRES` 减去 `AllocTRES` 检查实际余量。

```bash
(source /usr/local/slurm.secondary/env.sh && python3 "$HUB/scripts/cluster_ctl.py" status)
(source /usr/local/slurm.secondary/env.sh && scontrol show node -o 'gpu[16-19]')
```

### 存储与隔离

登录节点只做控制、下载和 CPU 检查。用 `tmux -L hpcuser_ar` 运行主控与独立的课题监听，保留个人代理和 Codex 的节点本地 SQLite。工作区位于 `/DEMOFS/sharedpool/labgroup/labacct6/hpcuser`，禁止写共享 HOME、上级目录和其他用户目录。按[插件规则](../../../rules/AGENTS.md)检查 Lustre 配额，低于 140 GiB 启动授权的清理，恢复至至少 150 GiB。触及 100 GiB 时暂停新写入作业。

计算节点断网。提前从登录节点把权重、数据和依赖下载到共享 Lustre，代码、日志、评测结果和持久检查点均保存在此。挂载一致时无需 rsync。投递前核对生成脚本。

- 计算作业启用 `HF_HUB_OFFLINE=1`、`TRANSFORMERS_OFFLINE=1` 和 `HF_DATASETS_OFFLINE=1`。
- `slurm-submit` 将 `TMPDIR`、`TRITON_CACHE_DIR`、`TORCHINDUCTOR_CACHE_DIR` 和 `CUDA_CACHE_PATH` 放在 `/dev/shm/hpcuser_${SLURM_JOB_ID}` 下，注册 EXIT 清理。避免向计算节点共享的 `/tmp` 和 `/var/tmp` 写大文件。

### 预览与监控

以下用 DemoCluster-A 演示。`--dry-run` 会生成 `.sbatch`，不会提交。核对申请、授权、预留和剩余预算后，按实际命令投递。默认信号为 `B:USR1@300`，任务脚本负责捕获信号并保存断点。续作用 `--dependency "afterany:$JOB_ID"` 指向同集群的前一个作业。

```bash
python3 "$HUB/scripts/cluster_ctl.py" slurm-submit --dry-run \
  --name exp01_mvp --partition temp --exclusive --time 01:55:00 \
  --workdir "$P" --cmd 'python3 src/train.py --config configs/exp01.yaml --resume-if-exists runs/exp01/last.ckpt'
```

保存作业 ID，台账记录 `democluster-a:<partition>/<node>` 或 `democluster-i:ai/<node>`、卡数与日志路径。用 `schedule` 定时检查。只有在目标节点有本项目运行中的作业时才可 SSH 探查分配情况。

```bash
python3 "$HUB/scripts/cluster_ctl.py" slurm-check \
  --job-id "$JOB_ID" --workdir "$P" --probe-gpus --tail 50
```

断线后先核对 `runs/slurm_jobs.jsonl`、原集群状态和真实产物。共享账号下同一 UID 可能有其他人的任务。撤单须核实原集群、项目工作目录和具体作业号，只用该集群环境下的 `cluster_ctl.py slurm-cancel --job-id "$JOB_ID"`。禁止 `scancel -u`、`pkill -u`、`killall` 和跨用户清理。

## 直连 SSH 模式

以下仅适用于 `scheduler_mode=ssh` 的独立部署。单机默认探测本机，多节点先根据 `config/cluster.example.json` 配置 `config/cluster.local.json`，核对 SSH 用户、地址、数据盘、保护目录和可选的 `gpu_auto_reserve`。

核对目标节点的 GPU 归属、可写空间和 inode。推荐列表不会分配显卡。相同路径在不同节点上可能指向不同磁盘。大文件放在获准的目标盘，软链接只能指向该节点可访问的路径。共享挂载需单独核实，冻结原料只读。

- `EXCLUDED_IN_USE` 或其他消费者持有的显卡不可占用。`RESERVED_BY_US` 表示备用卡，先在目标节点通过资源管理器领取。使用按消费者分配的服务时，运行 `"$CONTROL" acquire --consumer auto_research --count 1`，以实际返回的物理 ID 为准。`CONTROL` 是该节点的 `control.sh` 路径。
- `cluster_ctl.py` 的 GPU 任务会核对项目归属，在已配置的资源管理节点执行 `prepare-use`，并设置 `CUDA_DEVICE_ORDER=PCI_BUS_ID` 和 `CUDA_VISIBLE_DEVICES`。预检拒绝时核查分配记录，不要绕过。直连节点作业记录保存在个人 `.local/state/auto-research/cluster` 下，系统不会接管存量训练或自动归还显卡。
- 全部相关任务结束后，仅交还实际领用的卡。执行 `"$CONTROL" watch --consumer auto_research --gpus "$GPU"`。不要全量归还、停止常驻服务或清理其他任务。

### 同步、投递与核验

先核对目标 Python 环境和工作目录。`NODE` 是配置中的节点名，`WORK` 是目标节点的绝对路径。同步依赖 rsync，至少一端为当前节点。先预览，检查清单且确认授权后再移除 `--dry-run`。回传指标时交换源和目标，校验完整性后再处理副本。

```bash
python3 "$HUB/scripts/cluster_ctl.py" sync --dry-run \
  --src "$PWD/" --dst "$NODE:$WORK/" \
  --exclude .git --exclude .agents --exclude runs --exclude data --exclude checkpoints
```

以下为已授权训练的示例。替换 `GPU`、训练入口和预期产物。`--cmd` 传前台命令，避免再次后台化。每个作业使用独立的日志和 PID 文件。

```bash
python3 "$HUB/scripts/cluster_ctl.py" launch-bg --node "$NODE" \
  --gpus "$GPU" --workdir "$WORK" --min-free-gb 50 \
  --log runs/e01/train.log --pid-file runs/e01/train.pid \
  --expect runs/e01/metrics.json --cmd 'python3 src/train.py --config configs/e01.yaml'
```

保存回执中的 PID 和作业 ID，按检查点查询。这里的 `JOB` 是节点作业 ID，与 Astra 任务 ID 分开保存。

```bash
python3 "$HUB/scripts/cluster_ctl.py" check-job --node "$NODE" \
  --pid "$PID" --job-id "$JOB" --log "$WORK/runs/e01/train.log" --tail 50
```

`RUNNING` 表示尚在执行。`SUCCEEDED` 表示命令成功且指定产物通过更新检查，科研结论需另行验证。`FAILED` 时查看退出码和日志。`UNCONFIRMED` 或 `LOST` 时先核实进程身份、心跳和产物。仅凭旧 PID 的存活状态不能判定实验成功。
