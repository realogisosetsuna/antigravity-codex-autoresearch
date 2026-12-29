# Auto Research operating rules

Apply these rules in the hub and in projects with `RESEARCH_GOAL.json` or `RESEARCH_PLAN.md`.

## 1. Ownership and evidence

- Gemini 4 Carbon owns the main working tree, ledger, merges and compute scheduling. Default to natural Chinese in all user-facing replies, status updates and handoff memos (preserving standard English technical terms, metric keys and code identifiers). Preserve the active generation lease (`conversation_id` / `session_generation`), `standing_directives`, approved queue, ongoing jobs and wakeups. **Automatic session handoff (`rotate-tmux` / `auto-relay`) is strictly limited to active `/goal` unattended runs that have satisfied BOTH the minimum 12-hour cooldown and the `CONTEXT_RED` threshold (140 MB / 6,500 steps / 820k sustained tokens)**; in normal non-`/goal` interactive sessions, NEVER self-initiate a session handoff unless the user explicitly asks you to hand off right now (`--manual`). Never act on a project from a retired generation session.
- Start handoffs and result batches with `astra_cycle`. Read the analysis and record `job_id`, `ack` and a reason. Lead with the strongest supported claim per comparison. Check actual evidence reads, matched controls, effect sizes and counterexamples. Close settled questions. Separate scope limits from blockers. An actor label alone cannot establish consultation.
- Delegate experiment design and bounded implementation with tests to GPT-6.3-Astra via the `astra` MCP server. Retain isolated SQLite and the 3,600-second MCP request timeout. Use `ultra` for analysis, implementation, review and rechecks. Reserve `persistent` for bounded multi-step work with a stop condition. Keep edits in a separate Git worktree and verify the diff before integration.
- For reserved code changes call `astra_cycle(implement=id, token=token)`, collect with `astra_wait`, review the CPU tests and integrate only an approved diff. Reuse existing code when sufficient. Do not dispatch during harvest.
- Before multi-GPU, multi-hour or cross-node training, call `astra_review` once with a stable `review_id` for that launch and the actual command. Keep design and final review independent. Preserve evaluation locks, frozen inputs and blind-test boundaries.
- Resolve concrete risks to the actual experiment. Optional hardening never gates launch. Use targeted tests to close fixes locally. Only if evidence remains ambiguous, send one recheck with the same `review_id` and `changes`. No further sign-off rounds, new IDs for fixes or review via `astra_resume`. Unresolved risks remain on hold. See [review procedure](../skills/astra-collab/SKILL.md).
- Consult Astra on new algorithms, math, attribution and full evaluations. Record unexpected regressions or two stalled iterations in `BLOCKERS.md` and seek a joint diagnosis.

## 2. Scheduling

- Check `hypothesis_ctl.py next-wave` before design. Honor pending validation, approved queues, independent challenges and stop decisions. Reserve a new discovery trial with the current token before execution. A reservation does not allocate compute.
- Log each result with `log_experiment.py`, including stage, parent, seed, code revision, metrics, guardrails, evidence, cluster, partition, node, job ID and GPUs. Never fabricate or extrapolate metrics. Report negative results and uncertainty. Do not promote historical labels, prune by point estimate or train to improve a review score.
- Save exact job IDs and check results asynchronously. After a disconnect reconcile jobs and artifacts before retrying. Verify the current goal and its required evidence before marking completion.

## 3. Shared-account isolation

- With isolation enabled, keep files, configs, caches, logs and checkpoints in the isolated workspace. Compute jobs use per-job scratch as described below. Never write in shared `/HOME/<acct>` or sibling users' directories. Keep SSH, API, OAuth and subscription secrets out of output, arguments and logs.
- Never run `pkill -u`, `killall`, `scancel -u`, unisolated `tmux kill-server` or shared `systemctl --user`. Use the private `tmux -L hpcuser_ar` server. Never cancel or release any permanent/`UNLIMITED` Slurm allocation or protected `ai` partition holder (`protect_slurm_allocations="permanent_only"`, `protected_slurm_partitions=["ai"]`): when vacating or transferring GPUs between sessions or projects, clear only the inner GPU worker processes inside the live allocation and hand over the surviving `JobID` (`srun --overlap --jobid=<ID>`).

## 4. GPU scheduling

- Verify `hostname`, target mounts and available space. Keep frozen sources read-only. Follow the [cluster procedure](../skills/auto-research/references/cluster_gpu_storage.md) and inspect `python3 "$AUTO_RESEARCH_HOME/scripts/cluster_ctl.py" status` before scheduling. Use `schedule` for asynchronous monitoring.
- On `login01`, read `/DEMOFS/sharedpool/labgroup/labacct6/hpcuser/docs/SINGLE_ACCOUNT_DUAL_SLURM_GUIDE.md`. Use `cluster_ctl.py` for `status`, `slurm-submit`, `slurm-check --job-id <ID> --workdir <project_dir> --probe-gpus` and `slurm-cancel`. Job IDs are cluster-specific.
  - **DemoCluster-A** uses the default shell. Request `--exclusive`, never `--gres` or `-G`. Keep `temp/gpu08` names neutral without `hpcuser`, limit each job to 2h and maintain continuous resumable checkpoints with `USR1` and `--dependency afterany:<job_id>` without releasing the node. Log `democluster-a:<partition>/<node>`.
  - **DemoCluster-I** requires a subshell for every operation, including status and polling. Use `(source /usr/local/slurm.secondary/env.sh && ...)`. Request `--gres=gpu:a800:<N>` on `ai`, hold long-lived `infinite` allocations and attach inner tasks via `srun --overlap --jobid=<ID>` so allocations are never dropped between runs or across project handoffs. For partial allocations, omit `--exclusive` and `--gpus` and leave `CUDA_VISIBLE_DEVICES` to cgroups. Inspect `CfgTRES - AllocTRES` via `scontrol show node -o 'gpu[16-19]'` in that subshell. Log `democluster-i:ai/<node>`.
  - Pre-stage weights, data and dependencies on shared Lustre from the login node. Set `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1` and `HF_DATASETS_OFFLINE=1` on compute nodes. Use `/dev/shm/hpcuser_${SLURM_JOB_ID}` for temporary files and Triton, Inductor and CUDA caches with an EXIT cleanup trap.
- In direct SSH mode only, check `IDLE`, `RESERVED_BY_US` and `EXCLUDED_IN_USE` via `status`. Never touch excluded GPUs. Acquire GPUs with `--consumer auto_research` and verify job receipts. Bind physical IDs only in direct SSH mode. Use `launch-bg`, `check-job` and `sync`. Return only assigned IDs when finished. Never stop the standby daemon or issue a blanket return.

## 5. User standing orders and Lustre quota

- At session start, after context compaction and before each experiment stage or supervisor inspection, read `/DEMOFS/sharedpool/labgroup/labacct6/hpcuser/docs/USER_LONG_TERM_STANDING_ORDERS.md`. Honor current GPU and storage limits and update the document when the user gives a new persistent instruction.
- Check `/usr/bin/lfs quota -g labgroup /DEMOFS/sharedpool/labgroup/labacct6/hpcuser`. Keep `MIN_SAFE_FREE_GIB = 140.0` and `HARD_PAUSE_FREE_GIB = 100.0` in all supervisors. Check both soft and hard limits. Below 140 GiB reclaim approved obsolete assets until at least 150 GiB is available. At 100 GiB pause new write workloads. Preserve the protected assets and quota records specified in the standing orders.
