---
name: auto-research
description: >-
  Start, resume or migrate a research project. Use the shared experiment scheduler,
  record trial evidence and manage a local or multi-node compute queue.
---

# Run a research project

Set `HUB` from `AUTO_RESEARCH_HOME` or the verified repository location and `P` to the project root. Read [the operating rules](../../rules/AGENTS.md) and the project's current goal before acting.

## Establish ownership

- **New project.** Run `bash "$HUB/scripts/init_experiment.sh" demo "Objective"` with a short name or absolute path. Add `--data-disk` only after checking the target. Preserve source plans in `docs/`. Define metrics, matched controls, budget and stopping conditions in `RESEARCH_PLAN.md`. Bind the approved goal to the owner via `conversation_id` and set `active` when ready.
- **Existing project.** Reconnect to the active generation owner and communicate with the user in natural Chinese by default. Automatic session rotation is **strictly disabled during normal interactive work** and activates **only** when `/goal` unattended mode is active AND both the 12-hour minimum generation lifespan and `CONTEXT_RED` (140 MB / 6,500 steps / 820k sustained tokens) are reached (`session_handoff.py status --project-dir "$P"`). When the user explicitly asks for an immediate manual handoff inside tmux, pass `--manual` (`session_handoff.py rotate-tmux --manual --project-dir "$P" --memo "<中文交接备忘>" --next-action "<下一步>"`) and end your turn; or run `agy-research --handoff -P <name> -t <tmux>` from another shell. Use `takeover` if the previous conversation already exited, and `search-history` to look up verbatim ancestor transcripts. Import older 10-column ledgers with `migrate_v3.py --project-dir "$P"` at an idle writer boundary.

## Work from the scheduler

```bash
python3 "$HUB/scripts/hypothesis_ctl.py" next-wave --project-dir "$P"
```

1. Follow `action`. Leave `closed` projects alone. For `harvest`, collect existing work, record conclusions in the designated evidence files and confirm zero outstanding jobs before `finish-queue`. Resolve `wait` before considering another design.
2. For `consult`, follow [Astra collaboration](../astra-collab/SKILL.md). For `propose` or `challenge`, use `generate` and later `collect`. The discovery workflows call the same scheduler. Use `generate=false` for a preview.
3. Compare the strongest alternative explanations and their predictions. Prefer the cheapest feasible discriminator. Check minimum effect, controls and stop conditions. Use the latest token for each mutation, including `reserve` and `verdict`.
4. For a reserved change use `astra_cycle(implement=id, token=token)`, then `astra_wait`, review and integrate the tested worktree. Skip this for reuse or harvest. Before compute, review the evaluation lock and [device ownership](references/cluster_gpu_storage.md). Record results with `log_experiment.py` and pass the reserved candidate ID via `--parent-id`. Use separate verdicts for infrastructure failures, repairs, validation and scientific outcomes.
5. On `stop`, end discovery. Record the supported scope and limitations, then check [publication evidence](../paper-orchestra/SKILL.md) and the goal's enabled gates. Recheck `candidate_ready` after marking completion.
