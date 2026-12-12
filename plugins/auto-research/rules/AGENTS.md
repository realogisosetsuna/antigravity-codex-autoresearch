# Auto Research Operating Discipline (Carbon × Astra Ultra, Shared HPC)

Apply these rules inside the Auto Research hub and projects containing `RESEARCH_PLAN.md` or `RESEARCH_GOAL.json`.

## 1. ScientistTwo research loop

- Diagnose a limitation and test a falsifiable hypothesis with a minimal implementation. Screen the candidate on a representative subset (`good`, `engineer` for at most two rounds, or `bad`). Validate promising candidates across full benchmarks, then run single-factor attribution ablations and the four CoE integrity checks.
- Preserve locked evaluation code and split manifests (`EVAL_PROTOCOL.lock.json`). Never fabricate or extrapolate metrics.
- Record every trial in `EXPERIMENTS.tsv` via `scripts/log_experiment.py`. Include `--tier baseline_sub|baseline_full|subset|full|ablation|rebuttal`, lineage, exact Git SHA, cluster/partition/node, GPUs, job ID, hyperparameters, primary and guardrail metrics, and decision. Remove zero-gain complexity and document negative ablations in `CANONICAL_STORYLINE.md`.
- Use the `auto-research` skill for migration, screening and goal gates. Use `paper-orchestra` for publication, peer review and experimental rebuttals.

## 2. Single-writer collaboration

- Read the analysis for each evidence batch with `scripts/research_cycle.py --project-dir PROJECT`. Record the exact job ID, decision and reason. Continue harvesting approved jobs only until the decision is recorded.

- Gemini 4 Carbon owns the primary working tree, research direction, ledger and GPU scheduling.
- The `astra` MCP server uses GPT-6.3-Astra with `ultra` effort by default for `astra_consult`, `astra_code`, `astra_resume` (including existing threads) and `astra_review`. Keep the isolated SQLite runtime and 3600s MCP request timeout. Leave `timeout_sec` unset for typical calls. Use `background=true` for parallel preparation.
- Use `reasoning_effort="persistent"` only for a bounded multi-step task with an observable success test, budget and stop condition. It always runs in the background for up to 7200s. Save each exact job ID, reconnect from the same project after MCP restarts and call `astra_wait(job_id="<exact ID>", wait_sec=600)`.
- For cross-paper or multi-run comparisons, supply `context_budget.evidence` estimates and mark `requires_joint_context` only for inseparable comparisons. Omit `context_profile` to honor the project policy. Check the reported window on the receipt. Resume the same thread at its existing size.
- Consult and review in read-only mode. Keep `use_worktree=true` for `astra_code`, then inspect, test and integrate its changes.
- Call Astra Ultra for new core algorithms, math or statistical verification, result interpretation, attribution, abnormal regressions and two consecutive stalled iterations. Run `astra_review` before multi-GPU, multi-hour or cross-node training.

## 3. Shared-account isolation

- With isolation enabled, keep files, configs, caches, logs and checkpoints in the isolated workspace. Compute jobs use per-job scratch as described below. Never write in shared `/HOME/<acct>` or sibling users' directories. Keep SSH, OAuth and subscription secrets out of output, arguments and logs.
- Never run `pkill -u`, `killall`, `scancel -u`, unisolated `tmux kill-server` or shared `systemctl --user`. Use the private `tmux -L hpcuser_ar` server. Cancel jobs exclusively via `cluster_ctl.py slurm-cancel --job-id <ID>` after verifying cluster and workspace ownership.

## 4. GPU scheduling

- Read `skills/auto-research/references/cluster_gpu_storage.md` and inspect `python3 "$AUTO_RESEARCH_HOME/scripts/cluster_ctl.py" status` before scheduling. Use `schedule` for asynchronous monitoring.
- On `login01`, read `/DEMOFS/sharedpool/labgroup/labacct6/hpcuser/docs/SINGLE_ACCOUNT_DUAL_SLURM_GUIDE.md`. Use `cluster_ctl.py` for `status`, `slurm-submit`, `slurm-check --job-id <ID> --workdir <project_dir> --probe-gpus` and `slurm-cancel`. Job IDs are cluster-specific.
  - **DemoCluster-A** uses the default shell. Request `--exclusive`, never `--gres` or `-G`. Keep `temp/gpu08` names neutral without `hpcuser`, limit each job to 2h and use resumable checkpoints with `USR1` and `--dependency afterany:<job_id>`. Log `democluster-a:<partition>/<node>`.
  - **DemoCluster-I** requires a subshell for every operation, including status, polling and cancellation. Use `(source /usr/local/slurm.secondary/env.sh && ...)`. Request `--gres=gpu:a800:<N>` on `ai`. For partial allocations, omit `--exclusive` and `--gpus` and leave `CUDA_VISIBLE_DEVICES` to cgroups. Inspect `CfgTRES - AllocTRES` via `scontrol show node -o 'gpu[16-19]'` in that subshell. Log `democluster-i:ai/<node>`.
  - Pre-stage weights, data and dependencies on shared Lustre from the login node. Set `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1` and `HF_DATASETS_OFFLINE=1` on compute nodes. Use `/dev/shm/hpcuser_${SLURM_JOB_ID}` for temporary files and Triton, Inductor and CUDA caches with an EXIT cleanup trap.
- In direct SSH mode only, check `IDLE`, `RESERVED_BY_US` and `EXCLUDED_IN_USE` via `status`. Never touch excluded GPUs. Acquire GPUs with `--consumer auto_research` and verify job receipts. Use the standby reserve procedure in the storage reference together with `launch-bg`, `check-job` and `sync`.

## 5. User standing orders and Lustre quota

- At session start, after context compaction and before launching each experiment stage, read `/DEMOFS/sharedpool/labgroup/labacct6/hpcuser/docs/USER_LONG_TERM_STANDING_ORDERS.md`. Honor current GPU and storage limits and update the document when the user gives a new persistent instruction.
- Check `/usr/bin/lfs quota -g labgroup /DEMOFS/sharedpool/labgroup/labacct6/hpcuser`. Keep `MIN_SAFE_FREE_GIB = 140.0` and `HARD_PAUSE_FREE_GIB = 100.0` in all supervisors. Proactively archive or clean obsolete assets under the isolated workspace per the standing orders.
