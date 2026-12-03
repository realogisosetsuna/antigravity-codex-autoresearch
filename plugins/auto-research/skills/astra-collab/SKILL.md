---
name: astra-collab
description: >-
  Protocol for pairing Gemini 4 Carbon (Antigravity) with GPT-6.2-Astra (`ultra` reasoning effort
  by default) via the `auto-research-codex` MCP server (`astra_consult`, `astra_code`,
  `astra_resume`, `astra_review`, `astra_wait`). Activate whenever you need Astra Ultra to author
  complex experiment code, audit changes before GPU runs, debate hypotheses, or break research blockers.
---

# Carbon × Astra Ultra Collaboration Guide

All tools in the `auto-research-codex` MCP server invoke **GPT-6.2-Astra** with **`reasoning_effort="ultra"`** (*Maximum reasoning with automatic task delegation*) by default, backed by a **60-minute (`timeoutSeconds: 3600`)** MCP timeout window and a multi-threaded streaming job runner.

## 1. Escalation Policy & Effort Right-Sizing

Handle routine file edits, data inspection, glue scripts, and cluster scheduling yourself. Call Astra at high-leverage inflection points:
1. **0-to-1 Core Module Implementation (`astra_code`)**: Custom losses, samplers, model architectures, complex feature pipelines, or distributed evaluation logic (`ultra`).
2. **Stuck >= 2 Iterations (`astra_consult` -> `astra_resume`)**: Non-converging loss, NaN/OOM mysteries, metric regressions, or paper/architecture synthesis. Summarize evidence in `BLOCKERS.md` first and point Astra at exact files and line ranges rather than asking open-ended repo-wide scans.
3. **Pre-Flight Audit Before GPU Runs (`astra_review`)**: Mandatory independent check for train/val/test leakage, metric bugs, shape/broadcasting traps, cross-node path mismatches, and `CUDA_VISIBLE_DEVICES` safety before multi-hour or cross-node GPU runs.
4. **Effort Right-Sizing (`ultra` vs `high`)**:
   - Keep default `reasoning_effort="ultra"` (`3–12 min` typical runtime) for deep mathematical derivations, complex multi-file audits, paper storyline synthesis, and 0-to-1 algorithms.
   - Pass `reasoning_effort="high"` (`~1–2.5 min`) when you want a fast tactical sanity check on a small localized diff.
   - **Never pass small `timeout_sec` values (e.g. `120` or `300`)**: leave `timeout_sec` unset (defaults to `2400s` = `40 min`, with automatic minimum floors so Astra is never killed mid-thought).

## 2. Synchronous vs Non-Blocking Parallel Calls (`background=true` + `astra_wait`)

- **Standard Synchronous Mode (`background=false`, default)**:
  - Waits cleanly until Astra finishes (up to `3600s` without `3m0s` timeout) and returns the complete Markdown report + `thread_id`.
  - Because `codex_astra_mcp.py` is multi-threaded, you can also issue multiple independent `astra_consult` calls in parallel in the same turn.
- **Non-Blocking Background Mode (`background=true` -> `astra_wait`)**:
  - When delegating a heavy `5–15 min` `astra_consult` or `astra_code` (`ultra`) task while you still have local prep/GPU checks to perform, pass `background=true` (or `wait_sec=30`): the tool immediately returns `status: RUNNING` + `job_id`.
  - Once ready for Astra's answer, call `astra_wait(job_id="<job_id>", wait_sec=600)` to inspect live JSONL telemetry or collect the finished output.
  - If an earlier tool call in an un-reloaded session ever detached early, call `astra_wait(job_id="latest")` to recover the latest in-flight or completed result losslessly without re-running Codex!

## 3. Tool Reference & Worktree Merge Flow

- **`astra_consult(prompt, cwd, reasoning_effort="ultra", background=False, output_schema=...)`**:
  - Strict `read-only` mode. Point Astra at exact paths/line ranges; save the returned `thread_id` for `astra_resume`.
- **`astra_resume(thread_id, prompt, cwd, writable=False, reasoning_effort="ultra", background=False)`**:
  - Resumes the exact Codex session (`thread_id`) after running new experiments or counter-tests.
- **`astra_code(prompt, cwd, use_worktree=True, enable_network=True, add_dirs=[...], reasoning_effort="ultra", background=False)`**:
  - Astra implements and tests the module in an isolated Git worktree (`workspace-write` + network enabled) and reports its worktree path and branch.
  - **Integration step (owned by Carbon)**:
    1. Inspect diff (`git -C <cwd> diff HEAD..<astra_branch>` or against the reported worktree path);
    2. Run smoke test locally or on target GPU node via `cluster_ctl.py exec`;
    3. Merge/cherry-pick into the main branch and log the trial in `EXPERIMENTS.tsv`.
- **`astra_review(cwd, base_branch=..., commit_sha=..., focus_prompt=..., reasoning_effort="ultra", background=False)`**:
  - Resolve all `[BLOCKER]` and `[MAJOR]` findings before launching full GPU training.
- **`astra_wait(job_id="latest", wait_sec=600, cancel=False)`**:
  - Polls or awaits an in-flight Astra job, or recovers the latest completed run from memory / `logs/astra_calls/`.
