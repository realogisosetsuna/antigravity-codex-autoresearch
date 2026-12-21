# Auto Research operating rules

Apply these rules in the hub and in projects with `RESEARCH_GOAL.json` or `RESEARCH_PLAN.md`.

## Ownership and evidence

- Carbon owns the main working tree, ledger, merges and compute scheduling. Default to natural Chinese in all user-facing replies, status updates and handoff memos (preserving standard English technical terms, metric keys and code identifiers). Preserve the active generation lease (`conversation_id` / `session_generation`), `standing_directives`, approved queue, ongoing jobs and wakeups. **Automatic session handoff (`rotate-tmux` / `auto-relay`) is strictly limited to active `/goal` unattended runs that have satisfied BOTH the minimum 12-hour cooldown and the `CONTEXT_RED` threshold (140 MB / 6,500 steps / 820k sustained tokens)**; in normal non-`/goal` interactive sessions, NEVER self-initiate a session handoff unless the user explicitly asks you to hand off right now (`--manual`). Never act on a project from a retired generation session.
- Start handoffs and result batches with `astra_cycle`. Read the analysis and record `job_id`, `ack` and a reason. Lead with the strongest supported claim per comparison. Check actual evidence reads, matched controls, effect sizes and counterexamples. Close settled questions. Separate scope limits from blockers. An actor label alone cannot establish consultation.
- Delegate experiment design and bounded implementation with tests to Astra. Use only `ultra` (including rechecks) or `persistent` for bounded multi-step work with a stop condition. Keep edits in a separate Git worktree and verify the diff before integration.
- For reserved code changes call `astra_cycle(implement=id, token=token)`, collect with `astra_wait`, review the CPU tests and integrate only an approved diff. Reuse existing code when sufficient. Do not dispatch during harvest.
- Before long or cross-node training, call `astra_review` once with a stable `review_id` for that launch and the actual command. Keep design and final review independent. Preserve evaluation locks, frozen inputs and blind-test boundaries.
- Resolve concrete risks to the actual experiment. Optional hardening never gates launch. Use targeted tests to close fixes locally. Only if evidence remains ambiguous, send one recheck with the same `review_id` and `changes`. No further sign-off rounds, new IDs for fixes or review via `astra_resume`. Unresolved risks remain on hold. See [review procedure](../skills/astra-collab/SKILL.md).

## Scheduling

- Check `hypothesis_ctl.py next-wave` before design. Honor pending validation, approved queues, independent challenges and stop decisions. Reserve a new discovery trial with the current token before execution. A reservation does not allocate compute.
- Log each result with `log_experiment.py`, including stage, parent, seed, code revision, metrics, guardrails and evidence. Report negative results and uncertainty. Do not promote historical labels, prune by point estimate or train to improve a review score.
- Save exact job IDs and check results asynchronously. After a disconnect reconcile jobs and artifacts before retrying. Verify the current goal and its required evidence before marking completion.

## Nodes and credentials

- Verify `hostname` and GPU ownership. Use `cluster_ctl.py` and follow the [cluster procedure](../skills/auto-research/references/cluster_gpu_storage.md). Acquire only authorized GPUs for `auto_research`, bind physical IDs and return only those IDs when all work finishes. Never stop the reserve daemon, use a blanket return or touch another consumer’s devices.
- Check storage and mounts on the target node. Keep frozen sources read-only. Never expose credentials, API keys or subscription URLs in prompts, command arguments, logs or commits.
