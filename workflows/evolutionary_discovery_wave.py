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
import os
import sys
from datetime import datetime
from pathlib import Path

# The Antigravity workflow interpreter can omit __file__.
if os.environ.get("AUTO_RESEARCH_HOME"):
    hub_root = Path(os.environ["AUTO_RESEARCH_HOME"])
elif "__file__" in globals():
    hub_root = Path(__file__).resolve().parents[1]
else:
    hub_root = Path(args["project_dir"]).resolve().parents[1]
sys.path.insert(0, str(hub_root / "scripts"))
from ar_config import project_path
from hypothesis_ctl import find_item, load_tree, save_tree, select_wave

project_dir = project_path(args.get("project_dir") or (WORKSPACES[0] if WORKSPACES else "."), write=True)
round_idx = int(args.get("round_idx", 1))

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

tree_data = load_tree(project_dir)
initial_wave = select_wave(tree_data)
if not 1 <= round_idx <= int(tree_data.get("max_evolution_rounds", 4)):
    raise ValueError("Evolution round outside the configured discovery budget")


def register_candidate(candidate, pool):
    if find_item(tree_data, candidate["id"]):
        raise ValueError(f"Duplicate hypothesis: {candidate['id']}")
    tree_data[pool + "_pool"].append({
        **candidate, "pool": pool, "status": "queued", "stage": "subset",
        "engineer_rounds": 0, "history": [], "created_at": datetime.now().isoformat(timespec="seconds"),
    })


if not initial_wave["stop_exploration"] and not tree_data.get("seed_pool"):
    phase("Limitation Extraction & Novelty-Ranked Seed Pool (H_0)")
    seeded = await agent(
        f"Inspect `{project_dir}` (`RESEARCH_PLAN.md`, `EXPERIMENTS.tsv`, `BLOCKERS.md`, and baseline code).\n"
        f"1. Call `astra_consult` (`cwd='{project_dir}'`) to jointly diagnose 2-4 root mathematical/structural limitations "
        f"of the current SOTA baseline (avoid superficial hyperparameter tweaks).\n"
        f"2. Use `search_web` to verify literature novelty against recent ICLR/ICML/NeurIPS papers and propose 4 distinct "
        f"algorithmic seed ideas (`seed_01`..`seed_04`) ranked by `novelty_score` (1-10).\n"
        f"3. Return the structured limitations and seeds. The workflow alone updates the hypothesis tree.",
        schema=SEED_BATCH_SCHEMA,
        role="Limitation & Novelty Architect",
    )
    tree_data["limitations"].extend(seeded["limitations"])
    for seed in seeded["seeds"]:
        register_candidate(seed, "seed")
    save_tree(project_dir, tree_data)
    log(f"Initialized {len(seeded['seeds'])} novelty-ranked seed ideas.")

if not initial_wave["stop_exploration"] and not any(
    c["status"] == "queued" or c.get("round") == round_idx for c in tree_data["evolved_pool"]
):
    phase(f"Round {round_idx}: Trace-Driven Idea Evolution (Exploitation + Exploration)")
    evolved = await agent(
        f"Inspect ALL historical trials in `{project_dir}/EXPERIMENTS.tsv` (both `keep/good` successes AND `discard/bad` failures) "
        f"plus `{project_dir}/HYPOTHESIS_TREE.json`.\n"
        f"Consult `astra_consult` (`cwd='{project_dir}'`) to synthesize 1 high-leverage EVOLVED hypothesis for round {round_idx} "
        f"that resolves empirical failure modes. Return the structured candidate without editing the tree.",
        schema=EVOLVED_SCHEMA,
        role=f"Round {round_idx} Trace Evolver",
    )
    register_candidate({**evolved, "round": round_idx}, "evolved")
    tree_data["current_round"] = max(round_idx, tree_data.get("current_round", 0))
    save_tree(project_dir, tree_data)

wave = select_wave(tree_data)
wave_candidates = [c for c in wave["candidates"] if c["status"] == "queued"]
pending = [c for c in wave["candidates"] if c["status"] != "queued"]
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
) if wave_candidates else []

print(json.dumps({
    "round": round_idx,
    "stop_exploration": wave["stop_exploration"],
    "reason": wave.get("reason", ""),
    "pending": pending,
    "wave_plans": plans,
}, ensure_ascii=False, indent=2))
