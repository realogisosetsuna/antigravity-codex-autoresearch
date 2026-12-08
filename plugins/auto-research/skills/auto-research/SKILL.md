---
name: auto-research
description: >-
  End-to-end runbook for initializing, migrating, and running long-horizon autonomous research projects
  (Auto Research v2.0, ScientistTwo-enhanced) with Gemini 4 Carbon, GPT-6.2-Astra (ultra), two-fidelity
  dual-pool discovery, Occam's-razor attribution ablations, simulated peer-review rebuttal loops, 4-pillar
  CoE integrity audits, and cross-node GPU scheduling. Activate when starting, resuming, migrating, or converging experiments.
---

# Auto Research v2.0 Runbook (Carbon × Astra Ultra, ScientistTwo-Enhanced)

Locate the Auto Research hub via `$AUTO_RESEARCH_HOME` (or `~/auto_research`, or two levels above this plugin directory).
- For multi-node GPU scheduling, standby GPU reserve SOP, and storage routing, read [cluster_gpu_storage.md](./references/cluster_gpu_storage.md).
- For manuscript compilation, cross-family peer review, rebuttal-by-experiment, and CoE audits, activate the **`paper-orchestra`** skill.

## 1. Bootstrapping a New Project (or Migrating an In-Flight v1 Project)

### A. Brand-New Project
```bash
"${AUTO_RESEARCH_HOME:-$HOME/auto_research}/scripts/init_experiment.sh" \
  <exp_name> "<one-line objective>" --data-disk /mnt/data1/$USER
```
1. Archive user survey/plan Markdown files into `<project_dir>/docs/`, distill `<project_dir>/RESEARCH_PLAN.md`, and bind `"conversation_id"` in `RESEARCH_GOAL.json`.
2. **Reproduce baseline & lock evaluation harness (CoE I2)**:
   Once the canonical evaluation script(s) and split manifests are verified, hash-lock them so no iteration can ever reward-hack the evaluator:
   ```bash
   python3 "${AUTO_RESEARCH_HOME:-$HOME/auto_research}/scripts/lock_eval_protocol.py" lock \
     --project-dir <project_dir> --files scripts/eval.py configs/test_splits.json \
     --subset-cmd "..." --full-cmd "..."
   ```

### B. Seamless Live Migration of an In-Flight / Finishing v1 Project
For an already-running v1 project (with 10-column `EXPERIMENTS.tsv`), **never clobber active files mid-run**:
```bash
# 1. Read-only inspection of historical tiers (baseline / subset / full / ablation)
python3 "${AUTO_RESEARCH_HOME:-$HOME/auto_research}/scripts/migrate_project_v2.py" \
  --project-dir <project_dir> --dry-run

# 2. Non-destructive convergence scaffold (keeps 10-col EXPERIMENTS.tsv & active RESEARCH_GOAL.json intact,
#    creates HYPOTHESIS_TREE.json + CANONICAL_STORYLINE.md pre-populated from historical trials)
python3 "${AUTO_RESEARCH_HOME:-$HOME/auto_research}/scripts/migrate_project_v2.py" \
  --project-dir <project_dir>
```
(`log_experiment.py` and `stop_goal_gate.py` natively support BOTH 10-column v1 and 13-column v2 schemas.)

## 2. Two-Fidelity Dual-Pool Discovery Loop (`Subset -> Engineer(<=2) -> Full-Set`)

1. **Limitation-First Seed Pool + Balanced Waves (`HYPOTHESIS_TREE.json`)**:
   - Use `scripts/hypothesis_ctl.py` (or `run_workflow` on `workflows/evolutionary_discovery_wave.py`) to extract root mathematical/structural baseline limitations with `astra_consult` (`ultra`) + `search_web` novelty scoring.
   - Each wave tests **1 trace-evolved hypothesis (Exploitation, informed by both `good` and `bad` runs) + 1 fresh top-novelty seed (Exploration)** on a fast representative **Subset** (`--tier subset`) first.
2. **Bounded Tri-State Subset Critic (`good` / `engineer` / `bad`)**:
   - `good`: consistently beats reproduced subset baseline -> promote to `--tier full` across all multi-dataset benchmarks!
   - `engineer`: promising mechanism needing scale/LR/numerical tuning -> bounded to **at most 2 engineering rounds** (`hypothesis_ctl.py verdict` auto-prunes on round 3).
   - `bad`: fundamentally inferior -> prune immediately and log failure lesson.

## 3. Mandatory Attribution Ablation, Paper Orchestra & 4-Pillar CoE Gate

Before finalizing any SOTA claim or manuscript:
1. **Attribution & Occam's-Razor Pruning**: Run `workflows/ablation_attribution_critic.py` (`--tier ablation` single-factor Leave-One-Out runs). Strip `REDUNDANT_PRUNE` / `HARMFUL_PRUNE` patches, reject pure-confounder gains, and record negative ablations in `CANONICAL_STORYLINE.md`.
2. **Simulated Cross-Family Peer Review & Rebuttal-by-Experiment**: Run `workflows/peer_review_rebuttal_loop.py` (`<= 2` rounds). Answer empirical critiques with real supplementary GPU runs (`--tier rebuttal`), never text-only excuses.
3. **4-Pillar CoE Integrity Audit**: Run `python3 scripts/integrity_audit.py --project-dir <project_dir> --online` (`I1` score provenance, `I2` eval lock, `I3` zero-hallucination BibTeX/arXiv citations, `I4` line-by-line method–code alignment) before setting `"completed": true` in `RESEARCH_GOAL.json`.
