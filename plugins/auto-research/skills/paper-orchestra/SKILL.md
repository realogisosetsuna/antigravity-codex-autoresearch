---
name: paper-orchestra
description: >-
  End-to-end publication & monograph pipeline inspired by ScientistTwo: compiles verified Auto Research
  experiments into conference-grade LaTeX manuscripts or technical monographs with programmatic tables/figures,
  honest negative-ablation reporting, independent evidence-bound peer review, and
  4-pillar CoE Integrity Audits (score reproducibility, eval-lock compliance, zero-hallucination BibTeX, and
  line-by-line method-code alignment). Activate when converging experiments into a paper, monograph, or rebuttal.
---

# Paper Orchestra & CoE Integrity Runbook (Carbon × Astra Ultra)

Activate this skill whenever transitioning an Auto Research project from exploration into **canonical storyline convergence, paper/monograph drafting, simulated peer-review rebuttal, or final camera-ready auditing**.

## 1. Phase A — Attribution Convergence Before Writing (`CANONICAL_STORYLINE.md`)

Never draft prose directly from 100+ raw `EXPERIMENTS.tsv` rows. First converge the scientific truth:
1. Use workflows/ablation_attribution_critic.py with a claims list. Each claim identifies the factor, direction, minimum practical effect and matched pairs of registered control IDs.
2. Report paired deltas and interval. If controls or seeds are missing, report uncertainty and narrow the claim. Never prune on a point estimate.
3. **Honest Cautionary Findings Rule**: Report clean negative ablations and counter-intuitive trade-offs (e.g., where an intuitive geometric/RL heuristic underperforms a simpler baseline) as first-class empirical insights—never cherry-pick or hide them.

## 2. Phase B — Programmatic Artifact & Manuscript Compilation

Whether authoring a LaTeX paper (`paper/main.tex` + `paper/references.bib`) or an ICML/NeurIPS technical monograph (`docs/*.md`):
1. **Zero Hand-Typed Numbers**: Write a deterministic generator script (`paper/scripts/build_tables_figs.py` or `scripts/render_paper_artifacts.py`) that reads verified JSON/TSV evaluation outputs directly and emits LaTeX tables + 300-DPI vector/PNG figures.
2. **Verbatim Paper-Faithful Baselines**: Every baseline row must document exact data/compute parity and commit SHA in `CANONICAL_STORYLINE.md`.
3. **Line-by-Line Method–Code Map (`runs/method_code_alignment.json`)**:
   - Have `astra_review` verify every equation, loss weight, and algorithm step in the Method section against `src/` and write `runs/method_code_alignment.json`:
     ```json
     {
       "aligned": true,
       "discrepancies": [],
       "mappings": [
         {"claim": "Eq. (3) tangent-projected advantage", "file": "src/engine.py", "start_line": 712, "end_line": 748}
       ]
     }
     ```

## 3. Independent review

Run workflows/peer_review_rebuttal_loop.py with project_dir, manuscript, experiments and round_idx. Poll by rerunning that round after the jobs finish. Two fresh read-only Astra threads inspect methods and generalization. The host verifies receipts and scores. Preserve issue IDs and check changes only in round two. An unresolved critical issue vetoes acceptance. Only a decision-changing evidence gap warrants a candidate for scheduling. Never launch directly from peer feedback.

## 4. Phase D — 4-Pillar CoE Integrity Audit Gate (`integrity_audit.py`)

Before marking `"completed": true` in `RESEARCH_GOAL.json`, run:
```bash
python3 "${AUTO_RESEARCH_HOME:-$HOME/auto_research}/scripts/integrity_audit.py" \
  --project-dir <project_dir> --manuscript <paper/main.tex_or_docs/monograph.md> --online
```
All four checks in `runs/integrity_audit_report.json` MUST pass:
- **I1 Score Verification**: Every headline table/claim traces to a logged, reproducible run;
- **I2 Specification Compliance**: `EVAL_PROTOCOL.lock.json` checksums intact (zero evaluator tampering);
- **I3 Reference Verification**: `0` undefined `\cite{}` keys and `0` hallucinated arXiv/DOI/BibTeX references verified online;
- **I4 Method–Code Alignment**: `runs/method_code_alignment.json` confirms `aligned: true` with valid `src/` line ranges.
