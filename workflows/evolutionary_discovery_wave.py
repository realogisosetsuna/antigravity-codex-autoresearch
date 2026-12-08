# Antigravity Dynamic Workflow (`run_workflow` script)
# ScientistTwo-inspired Dual-Pool Discovery Wave:
#   Stage 1: Limitation Extraction <-> Astra Ultra Verifier + Web-Grounded Novelty Seed Pool (H_0)
#   Stage 2: Trace-Driven Idea Evolver (analyzing BOTH `good` and `bad` runs in EXPERIMENTS.tsv)
#   Stage 3: Balanced Wave Selection (`1 Evolved [Exploitation] + 1 Top-Novelty Seed [Exploration]`)
#   Stage 4: Parallel Subset Experiment Design & Astra Pre-Flight Critique
#
# Invoke via `run_workflow`:
#   ScriptPath="<auto_research_dir>/workflows/evolutionary_discovery_wave.py"
#   Args={"project_dir": "<auto_research_dir>/projects/<topic>", "round_idx": 1}

import json
from pathlib import Path

project_dir = str(Path(args.get("project_dir", WORKSPACES[0] if WORKSPACES else ".")).resolve())
round_idx = int(args.get("round_idx", 1))
hub_root = str(Path(__file__).resolve().parents[1]) if "__file__" in globals() else str(Path(project_dir).parents[1])

SEED_BATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "limitations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "mechanism": {"type": "string"},
                },
                "required": ["id", "title", "mechanism"],
            },
        },
        "seeds": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "hypothesis": {"type": "string"},
                    "novelty_score": {"type": "number"},
                    "closest_refs": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["id", "title", "hypothesis", "novelty_score", "closest_refs"],
            },
        },
    },
    "required": ["limitations", "seeds"],
}

EVOLVED_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "parent_ids": {"type": "array", "items": {"type": "string"}},
        "title": {"type": "string"},
        "hypothesis": {"type": "string"},
        "trace_rationale": {"type": "string"},
    },
    "required": ["id", "parent_ids", "title", "hypothesis", "trace_rationale"],
}

SUBSET_PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "candidate_id": {"type": "string"},
        "pool": {"type": "string"},
        "target_files": {"type": "array", "items": {"type": "string"}},
        "minimal_implementation_spec": {"type": "string"},
        "subset_eval_cmd": {"type": "string"},
        "tri_state_rubric": {
            "type": "object",
            "properties": {
                "good_threshold": {"type": "string"},
                "engineer_diagnostic_triggers": {"type": "string"},
                "bad_abort_condition": {"type": "string"},
            },
            "required": ["good_threshold", "engineer_diagnostic_triggers", "bad_abort_condition"],
        },
    },
    "required": ["candidate_id", "pool", "target_files", "minimal_implementation_spec", "subset_eval_cmd", "tri_state_rubric"],
}

tree_file = Path(project_dir) / "HYPOTHESIS_TREE.json"
tree_data = json.loads(tree_file.read_text(encoding="utf-8")) if tree_file.is_file() else {"seed_pool": [], "evolved_pool": []}

if not tree_data.get("seed_pool"):
    phase("Limitation Extraction & Novelty-Ranked Seed Pool (H_0)")
    seeded = await agent(
        f"Inspect `{project_dir}` (`RESEARCH_PLAN.md`, `EXPERIMENTS.tsv`, `BLOCKERS.md`, and baseline code).\n"
        f"1. Call `astra_consult` (`cwd='{project_dir}'`) to jointly diagnose 2-4 root mathematical/structural limitations "
        f"of the current SOTA baseline (avoid superficial hyperparameter tweaks).\n"
        f"2. Use `search_web` to verify literature novelty against recent ICLR/ICML/NeurIPS papers and propose 4 distinct "
        f"algorithmic seed ideas (`seed_01`..`seed_04`) ranked by `novelty_score` (1-10).\n"
        f"3. Persist them into `{project_dir}/HYPOTHESIS_TREE.json` via `{hub_root}/scripts/hypothesis_ctl.py`.",
        schema=SEED_BATCH_SCHEMA,
        role="Limitation & Novelty Architect",
    )
    log(f"Initialized {len(seeded['seeds'])} novelty-ranked seed ideas.")

phase(f"Round {round_idx}: Trace-Driven Idea Evolution (Exploitation + Exploration)")
evolved = await agent(
    f"Inspect ALL historical trials in `{project_dir}/EXPERIMENTS.tsv` (both `keep/good` successes AND `discard/bad` failures) "
    f"plus `{project_dir}/HYPOTHESIS_TREE.json`.\n"
    f"Consult `astra_consult` (`cwd='{project_dir}'`) to synthesize 1 high-leverage EVOLVED hypothesis for round {round_idx} "
    f"that resolves empirical failure modes observed in prior traces without stacking redundant complexity, and register it "
    f"via `hypothesis_ctl.py add-evolved --project-dir '{project_dir}' --round {round_idx} ...`.",
    schema=EVOLVED_SCHEMA,
    role=f"Round {round_idx} Trace Evolver",
)

tree_data = json.loads((Path(project_dir) / "HYPOTHESIS_TREE.json").read_text(encoding="utf-8"))
top_seed = next((s for s in tree_data.get("seed_pool", []) if s.get("status") == "queued"), None)
wave_candidates = [evolved] + ([top_seed] if top_seed else [])
log(f"Wave {round_idx} candidates: {[c['id'] for c in wave_candidates]}")

phase("Parallel Two-Fidelity Subset Experiment Design")
plans = await parallel(
    wave_candidates,
    lambda cand: agent(
        f"Project: `{project_dir}`\nCandidate Hypothesis:\n{json.dumps(cand, ensure_ascii=False, indent=2)}\n\n"
        f"Design a fast, controlled SUBSET experiment (respecting `{project_dir}/EVAL_PROTOCOL.lock.json` if present) "
        f"with explicit ScientistTwo tri-state decision thresholds (`Good` -> scale to Full-Set; "
        f"`Engineer` -> max 2 bounded diagnostic fixes; `Bad` -> prune immediately).",
        schema=SUBSET_PLAN_SCHEMA,
        role=f"Subset Planner ({cand['id']})",
    ),
)

print(json.dumps({"round": round_idx, "wave_plans": plans}, ensure_ascii=False, indent=2))
