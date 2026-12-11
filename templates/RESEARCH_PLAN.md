# Research Plan: {{PROJECT_NAME}}

- **Created**: {{CREATED_AT}}
- **Objective**: {{OBJECTIVE}}
- **Primary Orchestrator**: Gemini 4 Carbon (`agy`)
- **Partner Specialist / Auditor**: GPT-6.3-Astra (`astra` MCP)

## 1. Problem Statement & Success Criteria
- **Primary Metric**: `TODO (e.g., val_wer <= X% / macro_f1 >= Y)`
- **Guardrail Metrics**: `TODO (e.g., latency, RTF, memory, zero train/eval overlap)`
- **Baseline Command**: `TODO (e.g., python3 src/eval.py --split dev)`

## 2. Data & Compute Boundaries
- **Read-Only Source Manifests / Data**: `TODO`
- **Large Artifacts / Checkpoints Target (inside the isolated workspace)**: `TODO (symlink into ./runs or ./data)`
- **Authorized Node & GPU Cap**: `TODO (check the active cluster, partition, GPU limit and offline caches)`

## 3. Hypothesis Tree
Track seeds and evolved candidates in HYPOTHESIS_TREE.json. Record subset and full results separately.
- [ ] **H0 (Baseline)**: Reproduce clean baseline and record exact metric in `EXPERIMENTS.tsv`.
- [ ] **H1**: `TODO`
- [ ] **H2**: `TODO`
- [ ] **H3**: `TODO`

## 4. Verification & Stopping Protocol
1. Lock the confirmed evaluation code and splits with lock_eval_protocol.py. Smoke-test every code change on a tiny slice before full runs.
2. Run `astra_review` prior to multi-GPU or multi-hour training jobs.
3. Log every completed run into `EXPERIMENTS.tsv` via `log_experiment.py`.
4. Mark `"completed": true` in `RESEARCH_GOAL.json` only when primary + guardrail criteria and all enabled quality gates are verified. Document ablations and negative results in CANONICAL_STORYLINE.md.
