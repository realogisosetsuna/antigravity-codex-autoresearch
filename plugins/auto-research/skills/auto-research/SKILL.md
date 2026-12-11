---
name: auto-research
description: >-
  Initialize, migrate, resume and run Auto Research v2.0 projects from research plans with Gemini 4
  Carbon and GPT-6.3-Astra (ultra). Use the ScientistTwo two-fidelity dual-pool workflow, attribution
  ablations, simulated review, CoE integrity checks, Stop-hook gates and shared-account Slurm or
  multi-node SSH GPU scheduling.
---

# Auto Research v2.0 runbook (Carbon × Astra Ultra)

Use `$AUTO_RESEARCH_HOME` exported by `agy-research`. On `login01` the hub is `/DEMOFS/sharedpool/labgroup/labacct6/hpcuser/antigravity-codex-autoresearch`. In commands below, `$project_dir` is the absolute project path. Use Antigravity `run_workflow` for scripts under `$AUTO_RESEARCH_HOME/workflows/`, passing `project_dir` explicitly.

## 1. Initialize or migrate

### New project

Create a Git-backed project using a short name and a one-line objective.

```bash
"$AUTO_RESEARCH_HOME/scripts/init_experiment.sh" "$exp_name" "$objective"
project_dir="$AUTO_RESEARCH_HOME/projects/$exp_name"
```

On shared Lustre, keep the project and `runs/` inside the isolated workspace. Only on standalone systems with a separate, authorized data disk, append `--data-disk <external_dir>`.

1. Copy user-provided survey and plan documents into `docs/` and commit them. Write data paths, baseline commands, falsifiable hypotheses, primary and guardrail metrics, GPU budget and acceptance criteria in `RESEARCH_PLAN.md`.
2. Bind `conversation_id` in `RESEARCH_GOAL.json`. Set `active=true` and `completed=false` when commencing autonomous work. Choose `min_experiments`, `required_files` and, where applicable, `min_full_good_experiments`. The optional `quality_gates` switches default to false. Enable the checks required for this project (`require_eval_lock_verify`, `require_ablation_attribution`, `require_peer_review`, `require_integrity_audit`) and set `min_review_score` for peer review.
3. Ask `astra_consult` (`ultra`) to check data leakage, baseline validity and hypothesis priorities against the plan and source documents. Follow the scheduling rules below for every GPU run, including baseline reproduction.
4. Reproduce and log the subset and full baselines (`--tier baseline_sub` and `--tier baseline_full`, `--decision baseline`). Once verified, lock the actual evaluator and split manifests. Adapt these paths and commands to the project.

```bash
python3 "$AUTO_RESEARCH_HOME/scripts/lock_eval_protocol.py" lock \
  --project-dir "$project_dir" --files scripts/eval.py configs/test_splits.json \
  --subset-cmd "$subset_cmd" --full-cmd "$full_cmd"
python3 "$AUTO_RESEARCH_HOME/scripts/lock_eval_protocol.py" verify \
  --project-dir "$project_dir" --require-present
```

Keep `EVAL_PROTOCOL.lock.json` and the protected files intact throughout comparisons.

### In-flight v1 project

Inspect the inferred tiers before creating missing `HYPOTHESIS_TREE.json` and `CANONICAL_STORYLINE.md` from the historical trials.

```bash
python3 "$AUTO_RESEARCH_HOME/scripts/migrate_project_v2.py" --project-dir "$project_dir" --dry-run
# After reconciling inferred tiers with the original trial records
python3 "$AUTO_RESEARCH_HOME/scripts/migrate_project_v2.py" --project-dir "$project_dir"
```

Default migration preserves the active goal, ledger and existing tree/storyline. Both the logger and Stop hook support 10-column v1 and 13-column v2 ledgers. Defer optional schema conversion (`--upgrade-tsv`) until writers are idle. Enable v2 checks only according to the project goal.

## 2. Scheduling and isolation

Read [cluster_gpu_storage.md](./references/cluster_gpu_storage.md) and the plugin operating rules before scheduling. On `login01` first read `$AUTO_RESEARCH_HOME/../docs/SINGLE_ACCOUNT_DUAL_SLURM_GUIDE.md` and the current standing orders. Check `cluster_ctl.py status` for the scheduler mode. Use `recommend-gpus` within the authorized allocation. Smoke-test shapes, gradients and evaluation on CPU or a short debug job. Run `astra_review` before multi-GPU, multi-hour or cross-node runs.

- **Slurm**. Download weights, datasets and dependencies on the login node to shared Lustre. Use `cluster_ctl.py slurm-submit` with offline settings and per-job `/dev/shm/hpcuser_${SLURM_JOB_ID}` scratch for temporary files and compiler caches with EXIT cleanup. Monitor with `schedule` and `slurm-check --job-id <ID> --workdir <project_dir> --probe-gpus`. Cancel only via ownership-checked `slurm-cancel --job-id <ID>` on the originating cluster.
  - **DemoCluster-A** uses `--exclusive` without `--gres` or `-G`. For `temp/gpu08` use neutral job names without `hpcuser`, resumable checkpoints, `USR1` before timeout and `--dependency afterany:<job_id>` for 2h continuations.
  - **DemoCluster-I** requires `(source /usr/local/slurm.secondary/env.sh && ...)` for all operations, including queries and cancellations. Request `--gres=gpu:a800:<N>`. Leave physical GPU mapping to Slurm on partial allocations.
- **Direct SSH**. Use only available or properly claimed `RESERVED_BY_US` GPUs. Follow the storage reference to claim and release devices. Use `cluster_ctl.py launch-bg` and `schedule` with `check-job`.

## 3. Two-fidelity dual-pool discovery

1. Diagnose baseline limitations with `astra_consult` and check novelty against the literature with `search_web`. Record verified limitations and novelty-ranked seeds with `scripts/hypothesis_ctl.py` (`add-limitation`, `add-seed`). Use both successes and failures to derive the next hypothesis (`add-evolved`). Alternatively run `workflows/evolutionary_discovery_wave.py` with `project_dir` and `round_idx` to plan a wave.
2. Call `hypothesis_ctl.py next-wave --project-dir "$project_dir"`. Prioritize outstanding promotions and refinements. For fresh screening pair one evolved hypothesis with one high-novelty seed when available. Use the locked representative subset and define acceptance and failure thresholds before running. Delegate complex implementation to `astra_code` in an isolated worktree.
3. Record each run in `EXPERIMENTS.tsv` via `scripts/log_experiment.py` with `--tier`, `--parent-id`, `--round`, Git SHA, settings, primary and guardrail metrics, decision and raw evidence paths. Include cluster, partition, node, job ID and GPUs in `--notes` (e.g. `democluster-a:temp/gpu08` or `democluster-i:ai/gpu18`).
4. Update the tree using `hypothesis_ctl.py verdict` with the candidate ID, stage, trial ID, metric and feedback. A `good` subset result consistently beats the matched baseline and earns full multi-benchmark validation. For `engineer`, allow at most two diagnostic fixes before pruning on the third request. Prune `bad` immediately and document the failure. Record full results with `--stage full` and log `--tier full`. Consult Astra on interpretation and regressions.
5. When `next-wave` returns `stop_exploration=true`, compare full winners and move to attribution. Also respect the agreed experimental budget and goal.

## 4. Attribution, review and completion

- Run single-factor leave-one-out trials (`--tier ablation`) and `workflows/ablation_attribution_critic.py` for the winning `candidate_exp_id`. Remove `REDUNDANT_PRUNE` and `HARMFUL_PRUNE` components. Investigate confounders and report negative ablations in `CANONICAL_STORYLINE.md`.
- Before a publication claim, use `paper-orchestra` to generate evidence-backed artifacts and run `workflows/peer_review_rebuttal_loop.py` for up to two simulated cross-family review rounds. Resolve empirical gaps with real supplementary trials (`--tier rebuttal`).
- Run `scripts/integrity_audit.py --project-dir "$project_dir" --online` from the login node for score provenance, evaluation checksums, references and method–code alignment. Inspect the evidence and warnings. Set `completed=true` only after acceptance criteria and enabled quality gates genuinely pass.

## 5. Resume after disconnect

Read the plan, goal, tree, storyline, lock, `BLOCKERS.md`, `git log -n 5` and `log_experiment.py --show` / `--summary` from the project. Check `runs/slurm_jobs.jsonl` and the originating cluster's `status` / `slurm-check`, or `runs/active_job.json` and `check-job` for SSH. Reconcile queued and running jobs before submitting more. Recover Astra job and thread IDs from `$AUTO_RESEARCH_HOME/logs/astra_calls/`. Use `astra_wait` for outstanding results and `astra_resume` for follow-up analysis.
