#!/usr/bin/env python3
"""Zero-Disruption v1 -> v2 Project Migration & Tail-Phase Convergence Adapter.

Designed specifically for live, in-flight Auto Research v1 projects (e.g., projects already in
finishing exploration / ablation / paper-writing stages):
1. `--dry-run`       : Read-only audit & tier classification of all existing `EXPERIMENTS.tsv` rows.
2. Default live mode : Keeps existing 10-column `EXPERIMENTS.tsv` and active `RESEARCH_GOAL.json`
                       untouched (zero conflict with running `tmux` sessions!), while generating:
                       - `HYPOTHESIS_TREE.json` populated from historical trials;
                       - `CANONICAL_STORYLINE.md` pre-populated with baselines, top full-set winners,
                         detected leave-one-out ablations, and discarded cautionary runs.
3. `--upgrade-tsv`   : Atomically backs up `EXPERIMENTS.tsv` -> `EXPERIMENTS.v1.bak.tsv` and upgrades
                       all rows to the 13-column v2 multi-fidelity schema (`tier`, `parent_id`, `round_idx`).
4. `--enable-gates`  : Opt-in activation of v2 ScientistTwo quality gates (`eval_lock`, `ablation`,
                       `peer_review`, `integrity_audit`) in `RESEARCH_GOAL.json`.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

HUB_ROOT = Path(os.environ.get("AUTO_RESEARCH_HOME") or Path(__file__).resolve().parents[1]).resolve()
sys.path.insert(0, str(HUB_ROOT / "scripts"))
from ar_config import project_path  # noqa: E402
from lock_eval_protocol import cmd_lock  # noqa: E402
from log_experiment import HEADER_V1, HEADER_V2, clean_cell, infer_tier_from_v1_row, legacy_tags, parse_ledger  # noqa: E402


def build_storyline_seed_markdown(proj_name: str, rows: list[dict[str, str]]) -> str:
    baselines = [r for r in rows if (r.get("tier") or infer_tier_from_v1_row(r)).startswith("baseline") or r.get("decision") == "baseline"]
    full_winners = [r for r in rows if (r.get("tier") or infer_tier_from_v1_row(r)) == "full" and r.get("decision") in ("keep", "good")]
    ablations = [r for r in rows if (r.get("tier") or infer_tier_from_v1_row(r)) == "ablation"]
    discards = [r for r in rows if r.get("decision") in ("discard", "bad", "pruned_in_ablation")]

    lines = [
        f"# Canonical Scientific Storyline & Attribution Ledger (`{proj_name}`)",
        "",
        f"> Auto-synthesized v2 convergence scaffold from `{len(rows)}` logged trials in `EXPERIMENTS.tsv` "
        f"(`{len(baselines)}` baselines, `{len(full_winners)}` full-tier kept runs, `{len(ablations)}` ablations, `{len(discards)}` discarded/negative runs).",
        "> Run `workflows/ablation_attribution_critic.py` and `workflows/peer_review_rebuttal_loop.py` to finalize.",
        "",
        "---",
        "",
        "## 1. Fundamental Baseline Bottlenecks (Verified Limitations)",
    ]
    if baselines:
        for b in baselines[:5]:
            lines.append(f"- **`{b.get('exp_id')}`** (`{b.get('git_sha')}`): {b.get('hypothesis')} -> *{b.get('primary_metric')}*")
    else:
        lines.append("- *(Populate root mathematical/empirical baseline bottlenecks here)*")

    lines.extend(
        [
            "",
            "## 2. Minimal Canonical Method (`h_best` after Occam's-Razor Pruning)",
            "- **Core Formulation & Code Map**: *(Run `astra_review` to generate `runs/method_code_alignment.json` mapping equations to `src/<file>:<line>`)*",
            "- **Pruned Redundant Complexity**: *(Record any low-yield heuristics removed after ablation)*",
            "",
            "## 3. Latest Full-Benchmark Winning Arms & Paper-Faithful Baselines",
            "| `exp_id` | `git_sha` | Primary Metric | Guardrail / OOD Metrics | Notes |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
    )
    for w in full_winners[-12:]:
        lines.append(
            f"| `{w.get('exp_id')}` | `{w.get('git_sha')}` | {w.get('primary_metric', '-')[:90]} | "
            f"{w.get('guardrail_metrics', '-')[:90]} | {w.get('notes', '-')[:90]} |"
        )

    lines.extend(
        [
            "",
            "## 4. Detected Component-Level Ablations (Leave-One-Out Attribution)",
            "| `exp_id` | `git_sha` | Hypothesis / Factor Varied | Primary Metric | Guardrail Effect |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
    )
    if ablations:
        for ab in ablations[-15:]:
            lines.append(
                f"| `{ab.get('exp_id')}` | `{ab.get('git_sha')}` | {ab.get('hypothesis', '-')[:95]} | "
                f"{ab.get('primary_metric', '-')[:80]} | {ab.get('guardrail_metrics', '-')[:80]} |"
            )
    else:
        lines.append("| *(none detected yet)* | - | Run single-factor Leave-One-Out ablations via `ablation_attribution_critic.py` | - | - |")

    lines.extend(
        [
            "",
            "## 5. Honest Cautionary & Negative Findings (From Discarded / Falsified Trials)",
        ]
    )
    if discards:
        for d in discards[-8:]:
            lines.append(f"- **`{d.get('exp_id')}`**: {d.get('hypothesis')[:140]} -> *{d.get('notes')[:140]}*")
    else:
        lines.append("- *(Document falsified hypotheses or counter-intuitive trade-offs here as first-class paper insights)*")

    return "\n".join(lines) + "\n"


def build_tree_from_history(proj_name: str, rows: list[dict[str, str]]) -> dict[str, Any]:
    evolved_pool: list[dict[str, Any]] = []
    best_id: str | None = None
    for idx, r in enumerate(rows, start=1):
        tier = r.get("tier") or infer_tier_from_v1_row(r)
        dec = r.get("decision", "investigate")
        eid = r.get("exp_id", f"exp_{idx:03d}")
        if tier in ("baseline_sub", "baseline_full", "ablation", "rebuttal"):
            continue
        if dec in ("keep", "good"):
            status = "full_good" if tier == "full" else "promoted_full"
            if tier == "full":
                best_id = eid
        elif dec in ("discard", "bad"):
            status = "bad"
        else:
            status = "engineer_refine"
        tags = legacy_tags(r)
        parent = r.get("parent_id") or tags.get("parent")
        round_idx = r.get("round_idx") or tags.get("round", "")
        evolved_pool.append(
            {
                "id": eid,
                "pool": "evolved",
                "round": int(round_idx) if round_idx.isdigit() else 0,
                "parent_ids": [parent] if parent and parent != "-" else [],
                "title": eid,
                "hypothesis": r.get("hypothesis", ""),
                "trace_rationale": "Imported from v1 EXPERIMENTS.tsv history",
                "status": status,
                "stage": "full" if tier == "full" else "subset",
                "engineer_rounds": 0,
                "history": [
                    {
                        "timestamp": r.get("timestamp", ""),
                        "stage": "full" if tier == "full" else "subset",
                        "verdict": "good" if dec in ("keep", "good") else ("bad" if dec in ("discard", "bad") else "engineer"),
                        "exp_id": eid,
                        "metric": r.get("primary_metric", ""),
                        "feedback": r.get("notes", ""),
                    }
                ],
                "created_at": r.get("timestamp", dt.datetime.now().isoformat(timespec="seconds")),
            }
        )
    return {
        "schema_version": "2.0",
        "project": proj_name,
        "current_round": max((c["round"] for c in evolved_pool), default=0),
        "max_evolution_rounds": 4,
        "max_engineer_rounds": 2,
        "target_full_winners": 3,
        "selected_best_id": best_id,
        "limitations": [],
        "seed_pool": [],
        "evolved_pool": evolved_pool[-60:],
    }


def main() -> int:
    p = argparse.ArgumentParser(description="Non-destructively migrate an existing v1 Auto Research project to v2.0")
    p.add_argument("--project-dir", required=True, help="Target project root directory")
    p.add_argument("--dry-run", action="store_true", help="Inspect and classify historical experiments without writing any files")
    p.add_argument("--upgrade-tsv", action="store_true", help="Convert 10-col EXPERIMENTS.tsv to 13-col v2 schema (with .v1.bak.tsv backup)")
    p.add_argument("--lock-files", nargs="*", default=[], help="Optional evaluation scripts / split manifests to lock in EVAL_PROTOCOL.lock.json")
    p.add_argument(
        "--enable-gates",
        default="",
        help="Comma-separated v2 quality gates to activate in RESEARCH_GOAL.json (e.g. eval_lock,ablation,peer_review,integrity_audit)",
    )
    p.add_argument("--overwrite-storyline", action="store_true", help="Regenerate CANONICAL_STORYLINE.md even if it already exists")
    args = p.parse_args()

    proj_dir = project_path(args.project_dir, write=not args.dry_run)
    if not proj_dir.is_dir():
        print(f"Error: project directory does not exist: {proj_dir}", file=sys.stderr)
        return 1

    tsv_path = proj_dir / "EXPERIMENTS.tsv"
    hdr, rows = parse_ledger(tsv_path)
    if hdr not in (HEADER_V1, HEADER_V2):
        p.error("Expected a v1 or v2 EXPERIMENTS.tsv. Initialize a new project with init_experiment.sh.")
    is_v2_tsv = hdr == HEADER_V2

    tier_counts: dict[str, int] = collections.Counter()
    dec_counts: dict[str, int] = collections.Counter()
    for r in rows:
        t = r.get("tier") or infer_tier_from_v1_row(r)
        tier_counts[t] += 1
        dec_counts[r.get("decision", "-")] += 1

    print(f"=== Auto Research v2.0 Migration Inspection: `{proj_dir.name}` ===")
    print(f"  Project Path   : {proj_dir}")
    print(f"  TSV Schema     : {'v2 (13-col)' if is_v2_tsv else f'v1 ({len(hdr)}-col legacy)'} ({len(rows)} logged trials)")
    print(f"  Inferred Tiers : {dict(tier_counts)}")
    print(f"  Decisions      : {dict(dec_counts)}")

    if args.dry_run:
        print("  [DRY-RUN] Zero files modified. Ready for live non-destructive v2 migration whenever desired.")
        return 0

    outputs = ["HYPOTHESIS_TREE.json", "CANONICAL_STORYLINE.md"]
    if args.upgrade_tsv and not is_v2_tsv:
        outputs.extend(["EXPERIMENTS.tsv", "EXPERIMENTS.v1.bak.tsv", "EXPERIMENTS.tsv.v2tmp"])
    wanted = {g.strip().lower() for g in args.enable_gates.split(",") if g.strip()}
    unknown = wanted - {"eval_lock", "ablation", "peer_review", "review", "integrity_audit", "audit"}
    if unknown:
        p.error(f"Unknown quality gates: {sorted(unknown)}")
    if wanted:
        outputs.append("RESEARCH_GOAL.json")
        if not project_path(proj_dir / "RESEARCH_GOAL.json").is_file():
            p.error("--enable-gates needs an existing RESEARCH_GOAL.json")
    for name in outputs:
        project_path(proj_dir / name, write=True)

    # 1. Generate HYPOTHESIS_TREE.json if absent
    tree_path = proj_dir / "HYPOTHESIS_TREE.json"
    if not tree_path.is_file():
        tree_obj = build_tree_from_history(proj_dir.name, rows)
        tree_path.write_text(json.dumps(tree_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"  [CREATED] {tree_path} (imported {len(tree_obj['evolved_pool'])} recent lineage nodes)")
    else:
        print(f"  [KEEP]    {tree_path} already exists")

    # 2. Generate CANONICAL_STORYLINE.md if absent (or --overwrite-storyline)
    story_path = proj_dir / "CANONICAL_STORYLINE.md"
    if not story_path.is_file() or args.overwrite_storyline:
        story_md = build_storyline_seed_markdown(proj_dir.name, rows)
        story_path.write_text(story_md, encoding="utf-8")
        print(f"  [CREATED] {story_path} (tail-phase convergence & attribution scaffold)")
    else:
        print(f"  [KEEP]    {story_path} already exists")

    # 3. Optional 10-col -> 13-col TSV schema upgrade (only when explicitly requested)
    if args.upgrade_tsv and tsv_path.is_file() and not is_v2_tsv:
        bak_path = proj_dir / "EXPERIMENTS.v1.bak.tsv"
        shutil.copy2(tsv_path, bak_path)
        out_lines = ["\t".join(HEADER_V2)]
        for r in rows:
            tier = infer_tier_from_v1_row(r)
            tags = legacy_tags(r)
            v2_row = [
                clean_cell(r.get("timestamp")),
                clean_cell(r.get("exp_id")),
                clean_cell(tier),
                clean_cell(tags.get("parent", "-")),
                clean_cell(tags.get("round", "0")),
                clean_cell(r.get("git_sha")),
                clean_cell(r.get("actor")),
                clean_cell(r.get("hypothesis")),
                clean_cell(r.get("config_summary")),
                clean_cell(r.get("primary_metric")),
                clean_cell(r.get("guardrail_metrics")),
                clean_cell(r.get("decision")),
                clean_cell(r.get("notes")),
            ]
            out_lines.append("\t".join(v2_row))
        tmp_tsv = proj_dir / "EXPERIMENTS.tsv.v2tmp"
        tmp_tsv.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
        tmp_tsv.replace(tsv_path)
        print(f"  [UPGRADED] {tsv_path} -> 13-col v2 schema (backup saved at {bak_path})")

    # 4. Optional evaluation protocol lock
    if args.lock_files:
        lk_ns = argparse.Namespace(
            project_dir=str(proj_dir),
            files=args.lock_files,
            subset_cmd=None,
            full_cmd=None,
            primary_metrics=None,
            guardrail_metrics=None,
            inactive=False,
            notes="Locked during v2 migration",
        )
        if cmd_lock(lk_ns) != 0:
            return 1

    # 5. Optional RESEARCH_GOAL.json v2 quality gates opt-in
    if wanted:
        goal_path = proj_dir / "RESEARCH_GOAL.json"
        goal_cfg = json.loads(goal_path.read_text(encoding="utf-8"))
        gates = goal_cfg.setdefault(
            "quality_gates",
            {
                "require_eval_lock_verify": False,
                "require_ablation_attribution": False,
                "require_peer_review": False,
                "min_review_score": 7.5,
                "require_integrity_audit": False,
            },
        )
        if "eval_lock" in wanted:
            gates["require_eval_lock_verify"] = True
        if "ablation" in wanted:
            gates["require_ablation_attribution"] = True
        if "peer_review" in wanted or "review" in wanted:
            gates["require_peer_review"] = True
        if "integrity_audit" in wanted or "audit" in wanted:
            gates["require_integrity_audit"] = True
        goal_cfg["schema_version"] = "2.0"
        goal_path.write_text(json.dumps(goal_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"  [UPDATED] {goal_path} enabled v2 quality_gates={gates}")

    print("=== v2.0 Migration Complete ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
