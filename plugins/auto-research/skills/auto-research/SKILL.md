---
name: auto-research
description: >-
  End-to-end runbook for initializing, migrating, and running long-horizon autonomous research projects
  (Auto Research v3.2, ScientistTwo-enhanced) with Gemini 4 Carbon, GPT-6.3-Astra (ultra), two-fidelity
  bounded design, paired control attribution, evidence-bound reviews, 4-pillar
  CoE integrity audits, and cross-node GPU scheduling. Activate when starting, resuming, migrating, or converging experiments.
---

# Auto Research v3.2 Runbook (Carbon × Astra Ultra, ScientistTwo-Enhanced)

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

### B. Migrating a project at an idle writer boundary

Run scripts/migrate_v3.py --project-dir PROJECT for a preview. Read the expected changes. Add --apply TOKEN with the same options for an authorized migration. Keep the original conversation and jobs. The import rehearses restoration in private storage and never treats historical keeps as new wins. After an approved queue finishes, record the conclusion in its evidence reports. Use hypothesis_ctl.py finish-queue with a current token and data containing outstanding=0 and reason. Do not clear a pending queue to generate experiments.

## 2. Evidence-driven discovery

Run scripts/hypothesis_ctl.py next-wave --project-dir PROJECT first. Both discovery workflows use this scheduler. Harvest approved jobs and resolve pending validation first. Read scripts/research_cycle.py and record your decision and reason before new design. The workflow requests a read-only Astra proposal or independent challenge and returns a job receipt. Revisit after it finishes. Never invent a missing response or re-submit on a timeout.

Use the returned token for reserve and verdict. Only one discriminating design is eligible at a time. Check control availability, constraints, predictions and expected effect. Close infeasible branches. Delegate implementation and tests to astra_code in a worktree. A reservation never authorizes GPU use by itself. Log results with parent ID, stage, seed and evidence. After two inconclusive tests allow at most one independent discriminator. Do not use historical wins, renames or infra faults to change the evidence count.

## 3. Mandatory Attribution Ablation, Paper Orchestra & 4-Pillar CoE Gate

Before finalizing any SOTA claim or manuscript:
1. Use ablation_attribution_critic.py with paired controls, report uncertainty and avoid automatic pruning.
2. Use peer_review_rebuttal_loop.py with registered trial IDs. At most two rounds. Only decision-changing gaps can enter experiment design.
3. **4-Pillar CoE Integrity Audit**: Run `python3 scripts/integrity_audit.py --project-dir <project_dir> --online` (`I1` score provenance, `I2` eval lock, `I3` zero-hallucination BibTeX/arXiv citations, `I4` line-by-line method–code alignment) before setting `"completed": true` in `RESEARCH_GOAL.json`.
