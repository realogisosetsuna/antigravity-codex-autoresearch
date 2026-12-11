# Antigravity Dynamic Workflow (`run_workflow` script)
# ScientistTwo-inspired Cross-Family Simulated Peer-Review, Rebuttal-by-Experiment & Meta-Review Loop:
#   - Reviewer A (GPT-6.3-Astra `ultra` via `astra_consult`): Math rigor, code-method alignment, attribution, leakage
#   - Reviewer B (Independent Carbon Reviewer + `search_web`): Novelty vs literature, OOD breadth, clarity & presentation
#   - Meta-Reviewer & Rebuttal Planner: Converts empirical weaknesses into concrete GPU `rebuttal_experiments`
#     (max 2 review rounds to avoid Goodharting) and writes `<project_dir>/runs/peer_review_report.json`.
#
# Invoke via `run_workflow`:
#   ScriptPath="<auto_research_dir>/workflows/peer_review_rebuttal_loop.py"
#   Args={"project_dir": "<auto_research_dir>/projects/<topic>", "manuscript": "paper/main.tex", "round_idx": 1}

import json
from pathlib import Path

project_dir = str(Path(args.get("project_dir", WORKSPACES[0] if WORKSPACES else ".")).resolve())
manuscript = str(args.get("manuscript", "paper/main.tex"))
round_idx = int(args.get("round_idx", 1))
accept_threshold = float(args.get("accept_threshold", 7.5))

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "reviewer": {"type": "string"},
        "score_1_to_10": {"type": "number"},
        "strengths": {"type": "array", "items": {"type": "string"}},
        "weaknesses": {"type": "array", "items": {"type": "string"}},
        "questions_requiring_experiments": {"type": "array", "items": {"type": "string"}},
        "method_or_citation_discrepancies": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "reviewer",
        "score_1_to_10",
        "strengths",
        "weaknesses",
        "questions_requiring_experiments",
        "method_or_citation_discrepancies",
    ],
}

META_SCHEMA = {
    "type": "object",
    "properties": {
        "round": {"type": "integer"},
        "manuscript": {"type": "string"},
        "avg_score": {"type": "number"},
        "accept_threshold": {"type": "number"},
        "meta_decision": {
            "type": "string",
            "enum": ["Accept", "Run_Rebuttal_Experiments", "Refine_Core_Method"],
        },
        "meta_rationale": {"type": "string"},
        "rebuttal_experiments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string"},
                    "addresses_weakness": {"type": "string"},
                    "experiment_spec": {"type": "string"},
                    "target_table_or_figure": {"type": "string"},
                },
                "required": ["task_id", "addresses_weakness", "experiment_spec", "target_table_or_figure"],
            },
        },
        "manuscript_revision_checklist": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "round",
        "manuscript",
        "avg_score",
        "accept_threshold",
        "meta_decision",
        "meta_rationale",
        "rebuttal_experiments",
        "manuscript_revision_checklist",
    ],
}

phase(f"Round {round_idx}: Parallel Cross-Family Blind Peer Review (Astra Ultra + Carbon Scholar)")
reviewer_prompts = [
    (
        "Astra_Ultra_Reviewer",
        f"Project: `{project_dir}` | Manuscript: `{manuscript}`\n"
        f"Call `astra_consult` (`cwd='{project_dir}'`, `reasoning_effort='ultra'`) to act as a rigorous ICML/ICLR Senior Reviewer.\n"
        f"Audit `{manuscript}`, `EXPERIMENTS.tsv`, `CANONICAL_STORYLINE.md`, and `src/` for mathematical validity, "
        f"method-code exactness, single-factor ablation attribution, and baseline parity. Score strictly on the 1-10 ICLR/ICML scale.",
    ),
    (
        "Carbon_Literature_Reviewer",
        f"Project: `{project_dir}` | Manuscript: `{manuscript}`\n"
        f"Act as an independent top-venue Area Reviewer. Read `{manuscript}` and `EXPERIMENTS.tsv`, use `search_web` to check "
        f"recent 2025-2026 competing methods and verify key citations exist, evaluate OOD/multi-dataset breadth, negative-result "
        f"honesty, and figure/table clarity. Score strictly on the 1-10 ICLR/ICML scale.",
    ),
]

reviews = await parallel(
    reviewer_prompts,
    lambda item: agent(item[1], schema=REVIEW_SCHEMA, role=item[0]),
)

phase(f"Round {round_idx}: Meta-Review & Rebuttal-by-Experiment Synthesis")
meta = await agent(
    f"Project: `{project_dir}` | Manuscript: `{manuscript}` | Review Round: {round_idx} (max 2 rounds)\n"
    f"Acceptance threshold: {accept_threshold}/10.0\n"
    f"Peer Reviews JSON:\n{json.dumps(reviews, ensure_ascii=False, indent=2)}\n\n"
    f"Act as the Meta-Reviewer (Senior Area Chair):\n"
    f"1. Compute `avg_score` across both reviewers.\n"
    f"2. If `avg_score >= {accept_threshold}` and no critical factual/method discrepancy remains, emit `meta_decision = 'Accept'`.\n"
    f"3. If fundamental novelty/attribution fails even after ablations, emit `meta_decision = 'Refine_Core_Method'`.\n"
    f"4. Otherwise emit `meta_decision = 'Run_Rebuttal_Experiments'` and design 1-3 concrete, executable supplementary GPU "
    f"experiments (`rebuttal_experiments`)—NEVER rely on text-only excuses for empirical gaps.\n"
    f"5. Write `{project_dir}/runs/peer_review_report.json` containing `{{\"reviews\": ..., **meta}}`.",
    schema=META_SCHEMA,
    role="Area Chair Meta-Reviewer",
)

out_path = Path(project_dir) / "runs" / "peer_review_report.json"
out_path.parent.mkdir(parents=True, exist_ok=True)
full_payload = {**meta, "reviews": reviews}
out_path.write_text(json.dumps(full_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
log(f"Meta-Review Decision: {meta['meta_decision']} (avg_score={meta['avg_score']})")
print(json.dumps(full_payload, ensure_ascii=False, indent=2))
