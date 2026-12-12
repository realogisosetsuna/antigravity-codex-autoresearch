# {{PROJECT_NAME}}

Created {{CREATED_AT}}

{{OBJECTIVE}}

## Decision to make

- Primary metric, direction and minimum useful change
- Guardrails and unacceptable regressions
- Matched baseline, command and evaluation protocol
- Evidence that would narrow or overturn the claim

## Constraints

- Approved inputs, frozen manifests and sealed data boundaries
- Authorized cluster, partition, nodes, GPU limit, compute budget and deadlines
- Isolated artifact paths, offline dependencies and resumable checkpoints
- Existing queue, cluster-specific job IDs, expected artifacts and owner of the next check

## First discriminating test

| Explanation | Prediction under the same test | What would rule it out |
| --- | --- | --- |
| Proposed mechanism | | |
| Strongest alternative | | |

Specify the cheapest test, matched factors, seeds and stopping rule. Verify the evaluation lock and smoke-test the implementation. Run `astra_review` before multi-GPU, multi-hour or cross-node training. Record decisions in the scheduler and results in `EXPERIMENTS.tsv`. Keep the acceptance criteria consistent with `RESEARCH_GOAL.json`.
