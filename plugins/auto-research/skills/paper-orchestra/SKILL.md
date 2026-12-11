---
name: paper-orchestra
description: >-
  Compile verified Auto Research results into LaTeX manuscripts, technical monographs and rebuttals.
  Use the ScientistTwo attribution workflow, generated tables and figures, cross-family simulated
  peer review, supplementary experiments and four CoE integrity checks before publication.
---

# Paper Orchestra and CoE integrity checks (Carbon × Astra Ultra)

Use `$AUTO_RESEARCH_HOME` from the isolated launcher and pass the absolute `project_dir` to each Antigravity `run_workflow` call. Carbon owns the manuscript, experiment ledger, GPU allocation and integration. Follow the `auto-research` scheduling rules for all additional experiments.

## 1. Establish the canonical method

1. Run `$AUTO_RESEARCH_HOME/workflows/ablation_attribution_critic.py` with `candidate_exp_id` and `project_dir`. Verify `runs/ablation_attribution_report.json` against the original evaluation outputs. Complete any missing single-factor leave-one-out trials with `--tier ablation`.
2. Apply Occam's razor. Remove modules with negligible marginal gain (≤0.05%) or harmful effects on guardrail or out-of-distribution splits. Check interactions before discarding synergistic components. Resolve confounders such as mismatched training budgets. Repeat attribution after changes and require a `clean` verdict.
3. Record the minimal method, data and compute parity, baseline revisions, exact Git SHAs, ablations and negative findings in `CANONICAL_STORYLINE.md`. Include trade-offs and failed hypotheses in the write-up.

## 2. Generate tables, figures and manuscript

Use `paper/main.tex` and `paper/references.bib` for a LaTeX paper or `docs/*.md` for a technical monograph. Generate numerical results with a deterministic script such as `paper/scripts/build_tables_figs.py` reading verified JSON/TSV outputs. Emit tables and vector figures or 300-DPI PNGs. Never transcribe performance numbers by hand.

Ask `astra_review` to check every equation, weight and algorithmic step against the source. Carbon records the verified result in `runs/method_code_alignment.json`. Replace this example with real line ranges and include every discrepancy.

```json
{
  "aligned": true,
  "discrepancies": [],
  "mappings": [
    {"claim": "Eq. (3) tangent-projected advantage", "file": "src/engine.py", "start_line": 712, "end_line": 748}
  ]
}
```

## 3. Simulate cross-family peer review and run rebuttal experiments

Run `$AUTO_RESEARCH_HOME/workflows/peer_review_rebuttal_loop.py` for at most two rounds. Pass `project_dir`, `manuscript`, `round_idx` and `accept_threshold` matching the project's `min_review_score` (default 7.5).

- GPT-6.3-Astra `ultra` audits mathematics, baseline fairness, attribution, leakage and implementation.
- An independent Carbon reviewer uses `search_web` to assess novelty, citation accuracy, out-of-distribution breadth and clarity.
- Inspect `runs/peer_review_report.json`. For `Run_Rebuttal_Experiments`, address empirical critiques by executing the proposed supplementary experiments within the authorized budget. Log `--tier rebuttal`, regenerate tables and figures and revise the manuscript. For `Refine_Core_Method`, return to research. Acceptance requires both `Accept` and the target average score. Report unresolved gaps honestly.

## 4. Audit integrity before completion

Run on the login node, supplying the actual manuscript paths, including sections stored in separate files.

```bash
python3 "$AUTO_RESEARCH_HOME/scripts/integrity_audit.py" \
  --project-dir "$project_dir" --manuscript paper/main.tex \
  --require-eval-lock --require-alignment-file --online
```

Inspect all four results and warnings in `runs/integrity_audit_report.json`.

- **I1 Score provenance**. Trace each headline number to a reproducible logged run. Use `--repro-cmd` for a verified reproduction command when appropriate.
- **I2 Evaluation compliance**. Verify the locked evaluator and split manifests in `EVAL_PROTOCOL.lock.json`.
- **I3 Reference verification**. Resolve all citation keys and verify arXiv, DOI and BibTeX metadata against original sources. Check online coverage, including `--max-online` limits and network failures. A skipped reference still needs verification.
- **I4 Method–code alignment**. Confirm `aligned=true`, no unresolved discrepancies and complete mappings to valid source lines.

Set `completed=true` in `RESEARCH_GOAL.json` only after all four checks and project acceptance criteria pass.
