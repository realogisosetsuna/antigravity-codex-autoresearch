---
name: astra-collab
description: >-
  Protocol for pairing Gemini 4 Carbon (Antigravity) with GPT-6.3-Astra (`ultra` reasoning effort
  by default) via the `astra` MCP server (`astra_consult`, `astra_code`,
  `astra_resume`, `astra_review`, `astra_wait`). Activate whenever you need Astra Ultra to author
  complex experiment code, audit changes before GPU runs, debate hypotheses, or break research blockers.
---

# Carbon × Astra Ultra Collaboration Guide

The four task tools in the `astra` (`auto-research_astra`) MCP server invoke **GPT-6.3-Astra** with **`reasoning_effort="ultra"`** (*Maximum reasoning with automatic task delegation*) by default, backed by a **60-minute (`timeoutSeconds: 3600`)** per-request MCP timeout and a multi-threaded streaming job runner.

## 1. Escalation Policy & Effort Right-Sizing

Use astra_cycle on every result batch, goal handoff or proposed wave. Submit if missing. Read the result before recording a decision. Preserve the scheduled queue. Delegate bounded implementation and tests to Codex. Carbon owns status checks, validation of advice, merges and scheduling. Do not wait for a stall before involving Astra.
1. **0-to-1 Core Module Implementation (`astra_code`)**: Custom losses, samplers, model architectures, complex feature pipelines, or distributed evaluation logic (`ultra`).
2. **Stuck >= 2 Iterations (`astra_consult` -> `astra_resume`)**: Non-converging loss, NaN/OOM mysteries, metric regressions, or paper/architecture synthesis. Summarize evidence in `BLOCKERS.md` first and point Astra at exact files and line ranges rather than asking open-ended repo-wide scans.
3. **Pre-Flight Audit Before GPU Runs (`astra_review`)**: Mandatory independent check for train/val/test leakage, metric bugs, shape/broadcasting traps, cross-node path mismatches, and `CUDA_VISIBLE_DEVICES` safety before multi-hour or cross-node GPU runs.
4. **Effort selection**
   - Default to `ultra` for new hypotheses, interpreting results, mathematical derivations, attribution and independent review. Use `high` for a small local check.
   - Use `persistent` only when repeated steps have a verifiable exit condition. For example, ask `astra_code` to reproduce a failing CPU test in its worktree, fix it and rerun the specified regression suite. Bound attempts and runtime, and request a blocker report when the budget runs out. Do not delegate GPU scheduling or open-ended score optimization.

### Context planning for new calls

- Treat reasoning effort, time budget and context window as separate decisions. A difficult proof with short inputs can use Ultra with a standard window.
- For substantial evidence, supply `context_budget` with approximate additional token counts in `evidence` (papers, code, results, other), `tool_tokens` and `reply_tokens`. Count only evidence that needs to coexist. Avoid raw logs, held-out material and credentials. First identify exact tables, code ranges, counterexamples and decision criteria.
- Omit `context_profile` to respect project policy. The default is auto. It sets the model window on launch. Set `requires_joint_context` inside the budget only when a comparison cannot be chunked. Explicit choices are `standard`, `extended` and `inherit`. Use `context_profile="extended"` for a requested full-window audit.
- Read the job receipt and check reported effective capacity. If the budget is too large, split the work and report uncovered evidence. Resume keeps the existing thread window. For a different size start a fresh thread with goals, constraints, citations, outstanding tests and budget. Do not repeat training, edits or blind evaluations to resize context.

## 2. Waiting for results

- Ordinary calls wait for completion by default (process budget 2400s, cap 3600s). Pass `background=true` or a shorter `wait_sec` to work in parallel. A single wait returns by 3540s to fit inside the 3600s MCP request timeout.
- `reasoning_effort="persistent"` immediately returns a `job_id`, even with `background=false`. The process budget defaults to 7200s and can be shortened with `timeout_sec` (30–7200s). A detached supervisor continues across MCP restarts.
- Record each exact ID with the project. Use `astra_wait(job_id="<job_id>", wait_sec=600)` to check progress or collect the result. A timeout or cancellation can leave partial text. Treat it as incomplete. Never use `latest` to identify a particular concurrent run.

## 3. Tool Reference & Worktree Merge Flow

- **`astra_consult(prompt, cwd, reasoning_effort="ultra", background=False, output_schema=...)`**:
  - Strict `read-only` mode. Point Astra at exact paths/line ranges; save the returned `thread_id` for `astra_resume`.
- **`astra_resume(thread_id, prompt, cwd, writable=False, reasoning_effort="ultra", background=False)`**:
  - Continues the existing `thread_id` with the configured model and effort, including when upgrading an older thread.
- **`astra_code(prompt, cwd, use_worktree=True, enable_network=True, add_dirs=[...], reasoning_effort="ultra", background=False)`**:
  - Astra implements and tests the module in an isolated Git worktree (`workspace-write` + network enabled) and reports its worktree path and branch.
  - **Integration step (owned by Carbon)**:
    1. Inspect diff (`git -C <cwd> diff HEAD..<astra_branch>` or against the reported worktree path);
    2. Run smoke test locally or on target GPU node via `cluster_ctl.py exec`;
    3. Merge/cherry-pick into the main branch and log the trial in `EXPERIMENTS.tsv`.
- **`astra_review(cwd, base_branch=..., commit_sha=..., focus_prompt=..., reasoning_effort="ultra", background=False)`**:
  - Resolve all `[BLOCKER]` and `[MAJOR]` findings before launching full GPU training.
- **`astra_wait(job_id="<job_id>", wait_sec=600, cancel=False)`**:
  - Polls or awaits an in-flight Astra job, or retrieves the private result by exact ID after a restart. Latest is scoped to this client and ambiguous projects require an exact ID.
