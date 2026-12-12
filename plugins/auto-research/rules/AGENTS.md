# Auto Research Operating Discipline (Carbon × Astra Ultra, Multi-Node GPU)

When working inside an Auto Research project (any repository containing `RESEARCH_PLAN.md` or `RESEARCH_GOAL.json`, or tasks under the Auto Research hub):

1. **Closed-Loop Scientific Execution (ScientistTwo-Enhanced v2.0)**:
   - Follow the two-fidelity funnel: `Limitation Diagnosis -> Subset Screening (Good / Engineer<=2 / Bad) -> Full-Set Multi-Benchmark Validation -> Single-Factor Attribution Ablation -> CoE Integrity Audit`.
   - Never alter locked evaluation harnesses or test split manifests (`EVAL_PROTOCOL.lock.json`) to inflate metrics.
   - Record every trial into `EXPERIMENTS.tsv` via `scripts/log_experiment.py` (with `--tier subset|full|ablation|rebuttal`, exact Git SHA, primary + guardrail metrics, and decision). Prune zero-gain complexity after ablation and report negative ablations faithfully in `CANONICAL_STORYLINE.md`.
   - Monitor long local or remote GPU jobs asynchronously via `schedule` + `scripts/cluster_ctl.py check-job` rather than `sleep` loops.

2. **Single-Writer Dual-Agent Collaboration (Gemini 4 Carbon + GPT-6.3-Astra `ultra`)**:
   - You (Gemini 4 Carbon) own the primary working tree, experiment ledger, and cross-node GPU scheduling.
   - Every evidence batch goes to Codex for independent interpretation and a concrete experiment plan. Read scripts/research_cycle.py --project-dir PROJECT and record --job-id ID --ack accept|adapt|reject|defer --reason TEXT. Keep harvesting approved work. Delegate bounded implementation and tests to astra_code in an isolated worktree, inspect diffs and decide what to integrate. An actor label is never proof of consultation.
   - Use the `astra` MCP tools with GPT-6.3-Astra. Keep `ultra` for hard questions, result interpretation, attribution and review. The same model and effort defaults apply to `astra_resume` on existing threads.
   - For cross-paper or multi-run comparisons, supply `context_budget.evidence` estimates and mark `requires_joint_context` only for inseparable comparisons. Omit `context_profile` to honor the project policy. Check the reported window on the receipt. Resume the same thread at its existing size.
   - Choose `reasoning_effort="persistent"` only for a bounded multi-step task with an observable success test, a budget and a stop condition. It always runs in the background (up to 7200s). Save its `job_id` and use `astra_wait(job_id="<exact ID>", wait_sec=600)`. After an MCP restart, reconnect from the same project with that ID. Carbon retains GPU scheduling and research direction.
   - Default to read-only consultation (`astra_consult` / `astra_review`); when delegating code authoring (`astra_code`), keep `use_worktree: true` so Astra edits an isolated Git worktree, then verify and merge cleanly.
   - Escalate to Astra (`ultra`) at high-leverage points: (a) 0-to-1 core algorithm/module authoring, (b) >=2 consecutive stalled iterations or unresolved bugs, (c) mandatory `astra_review` before launching multi-GPU or cross-node training runs, or (d) mathematical/statistical verification.

3. **Multi-Node GPU Scheduling, Standby Reserve SOP & Storage**:
   - Never echo SSH credentials or subscription secrets to stdout, argv, or logs. Always use `scripts/cluster_ctl.py` (zero-echo SSH built in, configured via `config/cluster.local.json`).
   - **Standby GPU Reserve SOP (when `RESERVED_BY_US` / `gpu_reserve_24h` is active on a host)**:
     1. Run `cluster_ctl.py status`: `RESERVED_BY_US` GPUs appear ~100% busy in raw `nvidia-smi` because our standby daemon holds them, and ARE claimable; `EXCLUDED_IN_USE` GPUs belong to active production or other sessions — **never touch another task's `excluded_gpus`**.
     2. Before launching on a `RESERVED_BY_US` GPU `<ID>`, atomically claim & exempt it with `control.sh acquire --consumer auto_research --gpus <ID>` (never use `stop` or `kill`, never omit `--gpus`, and keep `<ID>` exempted across all rounds of an Auto Research loop).
     3. Bind explicitly with `export CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=<ID>` (`cluster_ctl.py exec/launch-bg --gpus <ID>` sets both automatically).
     4. Return borrowed `<ID>` via `control.sh watch --consumer auto_research --gpus <ID>` only after ALL experiment rounds finish (never run `watch --all`).
   - **Storage & Transfer**: `/mnt/data*` disks are node-local (not shared across hosts); shared NAS mounts are read directly where mounted (frozen raw archives are strictly read-only); use `cluster_ctl.py sync` (`rsync`) to push code to remote nodes and pull metrics/winning checkpoints back. Read `skills/auto-research/references/cluster_gpu_storage.md` before cross-node runs.
