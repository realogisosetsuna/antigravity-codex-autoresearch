---
name: paper-orchestra
description: >-
  Turn verified Auto Research trials into manuscripts, paired attribution analyses,
  independent reviews, rebuttals and evidence-bound integrity reports.
---

# Prepare a defensible manuscript

## Match claims to evidence

- Maintain `CANONICAL_STORYLINE.md`. Tie each claim to experiment IDs, code revision, data, compute budget, guardrails and negative findings. Generate tables and figures reproducibly from verified JSON or TSV outputs. Keep the generation script with the manuscript.
- Run `workflows/ablation_attribution_critic.py` with `project_dir` and `claims`. For each claim supply the factor, direction, minimum practical effect and pairs of control and treatment IDs. Require one changed factor per pair and at least two distinct seeds for an interval. Use the prespecified minimum effect. Report paired effects, intervals, missing controls and possible interactions.
- Ask `astra_review` with `purpose="alignment"` to check equations against implementation. Carbon records verified mappings in `runs/method_code_alignment.json`. Include `aligned`, `discrepancies` and `mappings` with `claim`, `file`, `start_line` and `end_line`. A valid line range alone cannot prove equivalence.

## Review independently

Use `workflows/peer_review_rebuttal_loop.py` with `project_dir`, an approved `manuscript`, evidence-backed `experiments` and `round_idx`. Two fresh read-only Astra threads assess methods and generalization. Collect by calling the same round again after completion.

Preserve issue IDs and cite evidence for resolutions. Only a decision-changing evidence gap goes back to the scheduler. Critical issues take priority over the mean. A second round requires revised evidence. After two rounds report the remaining limits or return to design.

## Verify delivery

Inspect `quality_gates` in the current goal. Run `scripts/integrity_audit.py --project-dir "$P"` from the hub and check the report's `coverage` and `missing` entries. Use `--require-eval-lock` and `--require-alignment-file` for explicit checks as needed. Use approved inputs for reproduction. Run `--online` only on the login node and account for every skipped reference. Recheck signatures after changes. Disclose unavailable checks, mixed evidence and unsupported claims before requesting sign-off.
