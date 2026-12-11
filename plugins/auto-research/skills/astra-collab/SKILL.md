---
name: astra-collab
description: >-
  Pair Gemini 4 Carbon (Antigravity) with GPT-6.3-Astra (ultra by default) via the astra MCP server.
  Use astra_consult, astra_code, astra_resume, astra_review and astra_wait to implement complex
  experiments, audit GPU runs, verify hypotheses, resolve blockers and track background work.
---

# Carbon × Astra Ultra collaboration

The four task tools on the `astra` MCP server (`auto-research_astra`) default to GPT-6.3-Astra with `reasoning_effort="ultra"`. This also applies to `astra_resume` on existing threads. The local bridge uses isolated SQLite, a multithreaded streaming runner and a 3600s MCP request timeout.

## 1. When to call Astra

Carbon handles routine edits, data inspection, cluster scheduling and the primary research ledger.

- Use `astra_consult` to review hypotheses, mathematical derivations, attribution and results. After two stalled iterations or an unexpected regression, summarize the evidence in `BLOCKERS.md`, including exact files, line ranges and metrics. Continue the discussion with `astra_resume`.
- Use `astra_code` for new core modules such as model architectures, samplers and distributed evaluation.
- Run `astra_review` before multi-GPU, multi-hour or cross-node training. Check leakage, metrics, shape errors, paths, GPU mapping and `/dev/shm` safety. Resolve all `[BLOCKER]` and `[MAJOR]` findings before launch.
- Keep `ultra` for research decisions, audits and complex implementation. Use `high` for small local checks. Choose `persistent` only for bounded multi-step work with a verifiable exit condition. For example, reproduce a failing CPU test, fix it in the isolated worktree and rerun the specified regression suite. Give an attempt limit, runtime budget and blocker reporting instructions. Keep GPU scheduling and research direction with Carbon.

### Context planning for new calls

- Treat reasoning effort, time budget and context window as separate decisions. A difficult proof with short inputs can use Ultra with a standard window.
- For substantial evidence, supply `context_budget` with approximate additional token counts in `evidence` (papers, code, results, other), `tool_tokens` and `reply_tokens`. Count only evidence that needs to coexist. Avoid raw logs, held-out material and credentials. First identify exact tables, code ranges, counterexamples and decision criteria.
- Omit `context_profile` to respect project policy. Default shadow mode records a suggestion and leaves CLI settings in place. Choose `auto` when the caller requests automatic selection. Set `requires_joint_context` inside the budget only when a comparison cannot be chunked. Explicit choices are `standard`, `extended` and `inherit`. Use `context_profile="extended"` for a requested full-window audit.
- Read the job receipt and check reported effective capacity. If the budget is too large, split the work and report uncovered evidence. Resume keeps the existing thread window. For a different size start a fresh thread with goals, constraints, citations, outstanding tests and budget. Do not repeat training, edits or blind evaluations to resize context.

## 2. Waiting for results

- Ordinary calls wait by default. Leave `timeout_sec` unset for the 2400s process budget (3600s cap, minimums of 1800s for `ultra` and 900s for `high`). Use `background=true` or a shorter `wait_sec` for parallel preparation. A single wait returns by 3540s, within the 3600s request limit. Progress notifications use a 15s heartbeat.
- `reasoning_effort="persistent"` immediately returns a `job_id` even with `background=false`. Its default budget is 7200s. Use `timeout_sec` to shorten it (30–7200s). An independent supervisor continues across MCP restarts.
- Save each exact `job_id` with the project and call `astra_wait(job_id="<job_id>", wait_sec=600)` to inspect progress or retrieve the result. A timeout or cancellation may leave incomplete output. After a disconnect, use the exact ID in the original project. Check for side effects before retrying a lost job. Never use `latest` to identify a particular concurrent call.

## 3. Sandbox and integration

- `astra_consult(prompt, cwd, output_schema=...)` runs read-only. Provide precise evidence and save the returned `thread_id`.
- `astra_resume(thread_id, prompt, cwd, writable=False)` continues that thread. On `login01`, inline key code and raw JSON metrics in read-only prompts and request analysis without shell commands because the sandbox may be unable to spawn `/bin/sh`.
- `astra_code(prompt, cwd, use_worktree=True, enable_network=True, add_dirs=[...])` works in a separate Git worktree with `workspace-write`. Keep writable directories inside the isolated workspace. Inspect the actual worktree diff and any committed changes, smoke-test locally or via `cluster_ctl.py`, then merge or cherry-pick the verified changes and log the trial.
- `astra_review(cwd, base_branch=..., commit_sha=..., focus_prompt=...)` provides independent read-only review. Select a commit or a base branch when applicable.
- `astra_wait(job_id="<job_id>", wait_sec=600, cancel=False)` polls the specified job. Use its final status and complete output when making decisions.
