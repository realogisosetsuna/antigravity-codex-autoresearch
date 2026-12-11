# Antigravity Dynamic Workflow (`run_workflow` script)
# ScientistTwo-inspired Mandatory Attribution & Occam's-Razor Ablation Critic:
#   - Decomposes the winning Full-Set method into single-factor Leave-One-Out ablations;
#   - Invokes GPT-6.3-Astra (`ultra`) to audit component attribution:
#       * Prunes dead/zero-gain buzzword components (`REDUNDANT_PRUNE`)
#       * Flags gains driven solely by generic training knobs (`CONFOUNDER_WARNING`)
#       * Elevates verified negative ablations / trade-offs into `CANONICAL_STORYLINE.md`
#   - Writes `<project_dir>/runs/ablation_attribution_report.json` (checked by `stop_goal_gate.py`).
#
# Invoke via `run_workflow`:
#   ScriptPath="<auto_research_dir>/workflows/ablation_attribution_critic.py"
#   Args={"project_dir": "<auto_research_dir>/projects/<topic>", "candidate_exp_id": "exp_best"}

import json
import os
import sys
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

project_dir = project_path(args.get("project_dir") or (WORKSPACES[0] if WORKSPACES else "."), write=True)
candidate_exp_id = str(args.get("candidate_exp_id", "latest_winner"))

ATTRIBUTION_SCHEMA = {
    "type": "object",
    "properties": {
        "candidate_exp_id": {"type": "string"},
        "verdict": {
            "type": "string",
            "enum": ["clean", "refine_prune_required", "missing_ablations", "rejected_confounder_only"],
        },
        "components": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "code_location": {"type": "string"},
                    "ablation_exp_id": {"type": "string"},
                    "marginal_effect": {"type": "string"},
                    "classification": {
                        "type": "string",
                        "enum": [
                            "ESSENTIAL",
                            "SYNERGISTIC",
                            "REDUNDANT_PRUNE",
                            "HARMFUL_PRUNE",
                            "CONFOUNDER_WARNING",
                        ],
                    },
                    "action": {"type": "string"},
                },
                "required": ["name", "code_location", "ablation_exp_id", "marginal_effect", "classification", "action"],
            },
        },
        "missing_ablation_plans": {"type": "array", "items": {"type": "string"}},
        "cautionary_negative_insights": {"type": "array", "items": {"type": "string"}},
        "minimal_method_summary": {"type": "string"},
    },
    "required": [
        "candidate_exp_id",
        "verdict",
        "components",
        "missing_ablation_plans",
        "cautionary_negative_insights",
        "minimal_method_summary",
    ],
}

out_path = project_path(project_dir / "runs" / "ablation_attribution_report.json", write=True)
project_path(project_dir / "CANONICAL_STORYLINE.md", write=True)
phase("Astra Ultra Component-Level Attribution & Occam's-Razor Audit")
report = await agent(
    f"Project directory: `{project_dir}` | Target candidate: `{candidate_exp_id}`\n\n"
    f"1. Inspect `{project_dir}/EXPERIMENTS.tsv`, `{project_dir}/RESEARCH_PLAN.md`, `{project_dir}/CANONICAL_STORYLINE.md` "
    f"(if present), `docs/`, and the actual implementation in `src/`.\n"
    f"2. Call `astra_consult` (`cwd='{project_dir}'`, `reasoning_effort='ultra'`) to perform a ruthless ScientistTwo "
    f"Attribution & Occam's-Razor Ablation Critique:\n"
    f"   - Map every distinct algorithmic term / loss / prior / architectural change in `{candidate_exp_id}` to `src/<file>:<line>`;\n"
    f"   - Check whether each component has a controlled single-factor Leave-One-Out ablation in `EXPERIMENTS.tsv`;\n"
    f"   - Classify each component: `ESSENTIAL`, `SYNERGISTIC`, `REDUNDANT_PRUNE` (negligible gain -> strip out!), "
    f"     `HARMFUL_PRUNE` (hurts OOD/guardrails -> remove!), or `CONFOUNDER_WARNING` (gain comes from unmatched compute/EMA/smoothing);\n"
    f"   - Distill honest negative/cautionary findings (falsified priors, anti-correlations) as first-class paper insights.\n"
    f"3. Return the full JSON verdict and update "
    f"`{project_dir}/CANONICAL_STORYLINE.md` with the verified attribution table and cautionary findings.",
    schema=ATTRIBUTION_SCHEMA,
    role="Astra Attribution Critic",
)

out_path.parent.mkdir(parents=True, exist_ok=True)
out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
log(f"Attribution verdict for {candidate_exp_id}: {report['verdict']}")
print(json.dumps(report, ensure_ascii=False, indent=2))
