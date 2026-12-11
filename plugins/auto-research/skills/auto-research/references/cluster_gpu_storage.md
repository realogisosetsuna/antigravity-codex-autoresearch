# GPU Scheduling Reference: Shared-Account Slurm + Lustre HPC & Multi-Node SSH

Always run `python3 "$AUTO_RESEARCH_HOME/scripts/cluster_ctl.py" status` first to inspect the active `scheduler_mode` (`slurm` vs `ssh`), storage layout, and queue ownership.

---

## 1. Mode A: Shared-Account Slurm + Lustre HPC (`login01` + `an*` Compute Nodes)

### Physical & Isolation Architecture
1. **Control vs. Compute Split**:
   - **Login Node (`login01`)**: CPU-only orchestrator with WAN proxy (`127.0.0.1:28432` 24/7 Mihomo supervisor or `127.0.0.1:18432` SSH tunnel). Runs `agy-research` (inside isolated `tmux -L hpcuser_ar`) and `codex_astra_mcp.py` (using node-local `/var/tmp` SQLite).
   - **GPU Compute Nodes (`gpu08` in `temp`, `selected nodes` in `ai`, 8× A800-80GB)**: Air-gapped (no internet access), scheduled via Slurm, and protected by `pam_slurm_adopt` (direct SSH works **only** while you have a `RUNNING` job on that node).
2. **Storage Hierarchy & Lustre IOPS Rules**:
   - **Shared Lustre (`/DEMOFS/sharedpool/.../hpcuser`)**: Mounted identically on `login01` and all `an*` nodes — **zero `rsync` needed**! Store code, pre-downloaded `$HF_HOME` models, datasets, logs, and `.pt`/`.safetensors` checkpoints here.
   - **Compute-Node RAM-Disk (`/dev/shm`, 504 GiB)**: `cluster_ctl.py slurm-submit` automatically creates `/dev/shm/<owner>_${SLURM_JOB_ID}` (`0700`) with an `EXIT` trap cleanup for `TMPDIR`, `TRITON_CACHE_DIR`, `TORCHINDUCTOR_CACHE_DIR`, and `CUDA_CACHE_PATH`. **Never** write checkpoints or large temp files to compute-node `/tmp` or `/var/tmp` (`32G` shared loop disk!).
3. **Shared-UID Multi-Tenant Safety**:
   - Multiple researchers share the same Linux UID (`labacct7`). `cluster_ctl.py status` separates **OUR jobs** (`hpcuser_*` / `WorkDir` under `hpcuser`) from **OTHER labmates' jobs**.
   - **Never** run `scancel -u`, `pkill -u`, or `killall`. Always cancel via `cluster_ctl.py slurm-cancel --job-id <ID>`.

### Dual Slurm clusters on login01

Read `$AUTO_RESEARCH_HOME/../docs/SINGLE_ACCOUNT_DUAL_SLURM_GUIDE.md` and the current allocation limits in the standing orders. Include the cluster with each job ID.

- The following examples use DemoCluster-A. Always request `--exclusive` and omit `--gres` and `-G`. Keep job names on `temp/gpu08` neutral, without `hpcuser`. Preserve active reservations according to the standing orders.
- For DemoCluster-I, wrap every command in `(source /usr/local/slurm.secondary/env.sh && ...)`. Use `ai` with `--gres=gpu:a800:<N>`. For a partial allocation omit `--exclusive` and `--gpus` so cgroups control the GPU mapping.

### Standard Slurm Workflow
```bash
HUB="${AUTO_RESEARCH_HOME}"

# 1. Inspect partitions, OUR queued/running jobs, and live GPUs on allocated nodes
python3 "$HUB/scripts/cluster_ctl.py" status
python3 "$HUB/scripts/cluster_ctl.py" recommend-gpus

# 2. Submit isolated Slurm job (auto-injects HF_HUB_OFFLINE=1 + /dev/shm scratch + USR1@300)
python3 "$HUB/scripts/cluster_ctl.py" slurm-submit \
  --name exp01_mvp \
  --partition temp \
  --workdir "$HUB/projects/my_exp" \
  --time 01:55:00 \
  --exclusive \
  --cmd 'python3 src/train.py --config configs/exp01.yaml --resume-if-exists runs/exp01/last.ckpt'

# 3. Chain a continuation slot automatically for >2h runs on `temp` (`gpu08`)
python3 "$HUB/scripts/cluster_ctl.py" slurm-submit \
  --name exp01_mvp_cont \
  --partition temp \
  --workdir "$HUB/projects/my_exp" \
  --time 01:55:00 \
  --exclusive \
  --dependency afterany:<FIRST_JOB_ID> \
  --cmd 'python3 src/train.py --config configs/exp01.yaml --resume-if-exists runs/exp01/last.ckpt'

# 4. Monitor asynchronously (pair with Antigravity `schedule` timer — never `sleep`!)
python3 "$HUB/scripts/cluster_ctl.py" slurm-check \
  --job-id <JOB_ID> --workdir "$HUB/projects/my_exp" --probe-gpus --tail 50

# 5. Safe ownership-verified cancellation (if early-stopped or superseded)
python3 "$HUB/scripts/cluster_ctl.py" slurm-cancel --job-id <CONT_JOB_ID>
```

---

## 2. Mode B: Direct Multi-Node SSH & Standby GPU Reserve (`scheduler_mode = "ssh"`)

When `config/cluster.local.json` configures SSH GPU hosts (`node1..nodeN` with node-local `/mnt/data*`):
1. Probe GPUs & disk space: `python3 "$HUB/scripts/cluster_ctl.py" status`
2. If `gpu_auto_reserve` (`RESERVED_BY_US`) is enabled, atomically acquire `<ID>` (`control.sh acquire --consumer auto_research --gpus <ID>`) before launching and return via `control.sh watch --consumer auto_research --gpus <ID>` only after all rounds finish (**never** touch `EXCLUDED_IN_USE` or run `watch --all`).
3. Sync code via `cluster_ctl.py sync`, launch via `cluster_ctl.py launch-bg --node <n> --gpus <ID>`, and verify the project and broker allocation via `prepare-use`. Save the receipt for `cluster_ctl.py check-job --node <n> --pid <pid> --job-id <id>`. Supply `--expect` for fresh outputs. A PID alone only indicates liveness.
