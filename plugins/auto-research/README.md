# Auto Research & Astra Bridge (`auto-research`)

Gemini 4 Carbon manages research projects and GPU scheduling. GPT-6.3-Astra provides technical advice, isolated implementation and independent review.

- **Astra MCP** (`astra`) provides `astra_consult`, `astra_code`, `astra_resume`, `astra_review` and `astra_wait`. The first four default to `ultra`, including on resumed threads. A single request has a 3600s timeout. Explicit `reasoning_effort="persistent"` starts a bounded background job (7200s cap). Keep the server running and collect the result with `astra_wait` and the exact `job_id`.
- **Project management** follows the ScientistTwo approach. Use the `auto-research` skill to initialize or migrate a project, lock evaluation, screen hypotheses on a subset and promote promising candidates to full validation. Use `paper-orchestra` for attribution, manuscript generation, simulated peer review, rebuttal experiments and four integrity checks. Use `astra-collab` for sandbox and job management.
- **Lifecycle hooks** protect the shared workspace, credentials, frozen archives, standby GPU daemons and locked evaluators. The Stop hook checks active goals and any enabled v2 quality gates. Existing v1 goals and ledgers remain supported.
- **Operating rules** in [rules/AGENTS.md](rules/AGENTS.md) cover single-writer ownership, experiment logging, shared-account Slurm isolation and direct SSH scheduling.
