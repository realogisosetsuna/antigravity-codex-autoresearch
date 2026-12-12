# 节点、显卡与存储

在课题根目录操作。`HUB` 指向系统仓库。单机默认探测本机，多节点先根据 `config/cluster.example.json` 配置 `config/cluster.local.json`，核对 SSH 用户、地址、数据盘、保护目录和可选的 `gpu_auto_reserve`。也可用 `AUTO_RESEARCH_CLUSTER_CONFIG` 指定配置路径。

## 选择资源

```bash
hostname
HUB="${AUTO_RESEARCH_HOME:-$HOME/auto_research}"
python3 "$HUB/scripts/cluster_ctl.py" status
python3 "$HUB/scripts/cluster_ctl.py" recommend-gpus --count 1 --min-free-gb 50
```

核对目标节点的 GPU 归属、可写空间和 inode。推荐列表不会分配显卡。相同路径在不同节点上可能指向不同磁盘。大文件放在获准的目标盘，软链接只能指向该节点可访问的路径。共享挂载需单独核实，冻结原料只读。

- `EXCLUDED_IN_USE` 或其他消费者持有的显卡不可占用。`RESERVED_BY_US` 表示备用卡，先在目标节点通过资源管理器领取。使用按消费者分配的服务时，运行 `"$CONTROL" acquire --consumer auto_research --count 1`，以实际返回的物理 ID 为准。`CONTROL` 是该节点的 `control.sh` 路径。
- `cluster_ctl.py` 的 GPU 任务会核对项目归属，在已配置的资源管理节点执行 `prepare-use`，并设置 `CUDA_DEVICE_ORDER=PCI_BUS_ID` 和 `CUDA_VISIBLE_DEVICES`。预检拒绝时核查分配记录，不要绕过。
- 全部相关任务结束后，仅交还实际领用的卡。执行 `"$CONTROL" watch --consumer auto_research --gpus "$GPU"`。不要全量归还、停止常驻服务或清理其他任务。

## 同步、投递与核验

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
