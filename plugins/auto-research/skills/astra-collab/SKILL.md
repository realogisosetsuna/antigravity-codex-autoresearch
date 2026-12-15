---
name: astra-collab
description: >-
  Use Astra for routine evidence analysis, experimental design, bounded implementation,
  code review and recovery of asynchronous Codex jobs in Auto Research.
---

# Work with Astra

Use the [MCP tools](../../README.md) from the project owner session. Pass the project root as `cwd` for individual model tasks.

## Analyze an evidence batch

1. Call `astra_cycle` after each batch. If the status is `new` and analysis is authorized, request `submit=true`. For `batching`, allow 60 seconds of quiet time, up to three minutes. For `pending`, keep the job ID and continue collecting approved results.
2. When `ready`, check `evidence.reads` for actual control, source and paired checks. Lead with the strongest supported quantitative claim for each comparator. Separate scope from blockers and close questions answered by existing evidence. Use `astra_consult` for a targeted check if needed. Do not send sealed evidence or secrets.
3. Call `astra_cycle` with the exact `job_id`, `ack` and `reason`. Choose `accept`, `adapt` or `reject` and explain what changes the next decision. Use `defer` for an unresolved issue and revisit it before advancing.
4. If blocked, capture the symptom, evidence, job ID and next falsifiable test in `BLOCKERS.md`. Confirm the state before considering a retry.

## Scope a task

- Use `ultra` for research decisions. Use `persistent` for a bounded multi-step job with explicit tests, runtime and stop conditions. It returns a job ID immediately and permits up to 7,200 seconds. For ordinary asynchronous work set `background=true`.
- Supply `context_budget.evidence` estimates for additional papers, code, results or other materials. Mark `requires_joint_context` inside the budget only when evidence must coexist. Omit `context_profile` to honor project policy. Verify the reported capacity.
- Collect a job with `astra_wait(job_id="exact ID", wait_sec=600)`, including after an MCP restart. Check for partial effects before resubmission. Resume only a compatible manual thread with `astra_resume`. For a different goal, window or independent reviewer, start fresh with a concise evidence handoff.

## Integrate changes

Use `astra_code` with `use_worktree=true` on a repository with an initial commit. Network access defaults to enabled. Scope access to what the task needs. Inspect the reported branch, uncommitted changes and tests before merging.

## Review a planned launch

1. Call `astra_review` once before long or cross-node training. Use a stable `review_id` for the experiment across repair commits. In `focus_prompt` give the actual command, inputs, key equations, controls, resource boundaries and relevant tests. Use Ultra for both passes. Keep final paper review separate.
2. Verify each blocker against the intended run. Record the trigger, evidence, impact and smallest fix. Distinguish missing prerequisites from code defects. Confirm a missing input once locally. Resolve unsubstantiated risks with evidence. Optional hardening, off-path scenarios and style suggestions require no fixes or review rounds.
3. Reuse current test reports. Test changed behavior and affected dependencies. Run the full suite only for broad changes, shared invariants or explicit requirements. Keep a minimal patch. Do not add general defenses solely for reviewer satisfaction.
4. If local evidence cannot settle a material issue, call `astra_review` once more with the same `review_id` and `changes` describing fixes and focused tests. After that, verify locally or defer the affected run. Never renew the review through a different key, consultation or resume. Missing evidence, a failed call or an exhausted budget cannot establish clearance. Keep unrelated approved work moving.
