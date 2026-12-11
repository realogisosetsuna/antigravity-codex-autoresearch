#!/usr/bin/env python3
"""ScientistTwo-style Dual-Pool Hypothesis Tree & Bounded Tri-State Funnel Controller.

Manages `<project_dir>/HYPOTHESIS_TREE.json`:
1. `limitations`: Structural/mathematical bottlenecks of the baseline (`Extractor <-> Verifier`).
2. `seed_pool` (H_0): High-novelty seed ideas sorted descending by `novelty_score` (Exploration).
3. `evolved_pool` (I_k): Trace-evolved hypotheses conditioned on BOTH `good` and `bad` runs (Exploitation).
4. Bounded Tri-State Funnel (`good` / `engineer` / `bad`):
   - Enforces `max_engineer_rounds` (default 2): if a candidate still requires `engineer` tuning after
     exhausting its engineering budget on the subset, it is deterministically pruned (`bad`).
   - `next-wave` schedules a balanced wave (`1 evolved + 1 untouched top-novelty seed` by default).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

from ar_config import project_path

TREE_FILENAME = "HYPOTHESIS_TREE.json"


def default_tree(project_name: str) -> dict[str, Any]:
    return {
        "schema_version": "2.0",
        "project": project_name,
        "current_round": 0,
        "max_evolution_rounds": 4,
        "max_engineer_rounds": 2,
        "target_full_winners": 3,
        "selected_best_id": None,
        "limitations": [],
        "seed_pool": [],
        "evolved_pool": [],
    }


def load_tree(proj_dir: Path) -> dict[str, Any]:
    tp = project_path(proj_dir / TREE_FILENAME)
    if not tp.is_file():
        return default_tree(proj_dir.name)
    return json.loads(tp.read_text(encoding="utf-8"))


def save_tree(proj_dir: Path, data: dict[str, Any]) -> Path:
    tp = project_path(proj_dir / TREE_FILENAME, write=True)
    # Keep seed_pool sorted descending by novelty_score (s_i >= s_j)
    data["seed_pool"] = sorted(
        data.get("seed_pool") or [],
        key=lambda x: (-float(x.get("novelty_score") or 0.0), str(x.get("id") or "")),
    )
    tp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return tp


def find_item(data: dict[str, Any], item_id: str) -> dict[str, Any] | None:
    for pool_key in ("seed_pool", "evolved_pool"):
        for item in data.get(pool_key) or []:
            if item.get("id") == item_id:
                return item
    return None


def cmd_init(args: argparse.Namespace) -> int:
    proj_dir = project_path(args.project_dir)
    tp = project_path(proj_dir / TREE_FILENAME)
    if tp.is_file() and not args.force:
        print(f"{tp} already exists (pass --force to overwrite).")
        return 0
    tree = default_tree(proj_dir.name)
    tree["max_engineer_rounds"] = args.max_engineer_rounds
    tree["max_evolution_rounds"] = args.max_evolution_rounds
    tree["target_full_winners"] = args.target_winners
    save_tree(proj_dir, tree)
    print(f"Initialized {tp}")
    return 0


def cmd_add_limitation(args: argparse.Namespace) -> int:
    proj_dir = project_path(args.project_dir)
    tree = load_tree(proj_dir)
    lims = tree.setdefault("limitations", [])
    lid = args.id or f"L{len(lims) + 1:02d}"
    lims.append(
        {
            "id": lid,
            "title": args.title.strip(),
            "mechanism": args.mechanism.strip(),
            "verified_by_astra": bool(args.verified),
            "created_at": dt.datetime.now().isoformat(timespec="seconds"),
        }
    )
    save_tree(proj_dir, tree)
    print(f"Added limitation {lid} -> {proj_dir / TREE_FILENAME}")
    return 0


def cmd_add_seed(args: argparse.Namespace) -> int:
    proj_dir = project_path(args.project_dir)
    tree = load_tree(proj_dir)
    seeds = tree.setdefault("seed_pool", [])
    sid = args.id or f"seed_{len(seeds) + 1:02d}"
    if find_item(tree, sid):
        print(f"Error: hypothesis id `{sid}` already exists.", file=sys.stderr)
        return 1
    seeds.append(
        {
            "id": sid,
            "pool": "seed",
            "title": args.title.strip(),
            "hypothesis": args.hypothesis.strip(),
            "targets_limitations": args.limitations or [],
            "novelty_score": round(float(args.novelty), 2),
            "closest_refs": args.refs or [],
            "status": "queued",
            "stage": "subset",
            "engineer_rounds": 0,
            "history": [],
            "created_at": dt.datetime.now().isoformat(timespec="seconds"),
        }
    )
    save_tree(proj_dir, tree)
    print(f"Added seed hypothesis {sid} (novelty={args.novelty}) -> {proj_dir / TREE_FILENAME}")
    return 0


def cmd_add_evolved(args: argparse.Namespace) -> int:
    proj_dir = project_path(args.project_dir)
    tree = load_tree(proj_dir)
    ev = tree.setdefault("evolved_pool", [])
    eid = args.id or f"evol_r{args.round}_{len(ev) + 1:02d}"
    if find_item(tree, eid):
        print(f"Error: hypothesis id `{eid}` already exists.", file=sys.stderr)
        return 1
    if not 1 <= args.round <= int(tree.get("max_evolution_rounds", 4)):
        print("Evolution round outside the configured discovery budget.", file=sys.stderr)
        return 1
    tree["current_round"] = max(int(tree.get("current_round") or 0), int(args.round))
    ev.append(
        {
            "id": eid,
            "pool": "evolved",
            "round": int(args.round),
            "parent_ids": args.parents or [],
            "title": args.title.strip(),
            "hypothesis": args.hypothesis.strip(),
            "trace_rationale": args.rationale.strip(),
            "status": "queued",
            "stage": "subset",
            "engineer_rounds": 0,
            "history": [],
            "created_at": dt.datetime.now().isoformat(timespec="seconds"),
        }
    )
    save_tree(proj_dir, tree)
    print(f"Added evolved hypothesis {eid} (round={args.round}, parents={args.parents}) -> {proj_dir / TREE_FILENAME}")
    return 0


def cmd_verdict(args: argparse.Namespace) -> int:
    proj_dir = project_path(args.project_dir)
    tree = load_tree(proj_dir)
    item = find_item(tree, args.id)
    if item is None:
        print(f"Error: hypothesis `{args.id}` not found in {proj_dir / TREE_FILENAME}", file=sys.stderr)
        return 1

    max_eng = int(tree.get("max_engineer_rounds", 2))
    stage = args.stage or item.get("stage") or "subset"
    verdict = args.verdict

    note = args.feedback.strip()
    if verdict == "engineer":
        used = int(item.get("engineer_rounds") or 0) + 1
        item["engineer_rounds"] = used
        if used > max_eng:
            verdict = "bad"
            note = f"[Auto-Pruned: exhausted max_engineer_rounds={max_eng}] {note}"
            item["status"] = "bad"
        else:
            item["status"] = "engineer_refine"
            item["stage"] = stage
    elif verdict == "good":
        if stage == "subset":
            item["status"] = "promoted_full"
            item["stage"] = "full"
        else:
            item["status"] = "full_good"
            item["stage"] = "full"
    elif verdict == "bad":
        item["status"] = "bad"
        item["stage"] = stage
    elif verdict == "pruned_in_ablation":
        item["status"] = "pruned_in_ablation"

    item.setdefault("history", []).append(
        {
            "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
            "stage": stage,
            "verdict": verdict,
            "exp_id": args.exp_id or "",
            "metric": args.metric or "",
            "feedback": note,
        }
    )
    if args.select_best:
        if item["status"] != "full_good":
            print("Only a full-benchmark winner can be selected.", file=sys.stderr)
            return 1
        tree["selected_best_id"] = item["id"]
    elif tree.get("selected_best_id") == item["id"] and item["status"] != "full_good":
        tree["selected_best_id"] = None

    save_tree(proj_dir, tree)
    print(
        f"Updated `{item['id']}`: status={item['status']}, stage={item.get('stage')}, "
        f"engineer_rounds={item.get('engineer_rounds')}/{max_eng}"
    )
    return 0


def select_wave(tree: dict[str, Any], num_evolved: int = 1, num_seed: int = 1) -> dict[str, Any]:
    """Use the same limits and candidate ordering in the CLI and Antigravity workflow."""
    all_items = (tree.get("seed_pool") or []) + (tree.get("evolved_pool") or [])

    full_winners = [x for x in all_items if x.get("status") == "full_good"]
    target_w = int(tree.get("target_full_winners") or 3)
    if len(full_winners) >= target_w:
        payload = {
            "stop_exploration": True,
            "reason": f"Collected {len(full_winners)}/{target_w} full-benchmark `Good` winners; ready for Selector & Ablation Attribution.",
            "full_winners": [x["id"] for x in full_winners],
            "candidates": [],
        }
        return payload

    # Priority 1: in-flight promotions to full-set or bounded engineer refinements
    in_flight = [x for x in all_items if x.get("status") in ("promoted_full", "engineer_refine")]
    picked: list[dict[str, Any]] = list(in_flight)

    # Priority 2: Balanced Dual-Pool (`num_evolved` exploitation + `num_seed` exploration)
    evolved_q = [x for x in (tree.get("evolved_pool") or []) if x.get("status") == "queued"]
    seed_q = [x for x in (tree.get("seed_pool") or []) if x.get("status") == "queued"]

    picked.extend(evolved_q[:num_evolved])
    picked.extend(seed_q[:num_seed])

    exhausted = not picked and int(tree.get("current_round", 0)) >= int(tree.get("max_evolution_rounds", 4))
    payload = {
        "stop_exploration": exhausted,
        "reason": "Evolution budget exhausted." if exhausted else "",
        "full_winners_count": len(full_winners),
        "target_full_winners": target_w,
        "queued_evolved_remaining": len(evolved_q),
        "queued_seed_remaining": len(seed_q),
        "candidates": picked,
    }
    return payload


def cmd_next_wave(args: argparse.Namespace) -> int:
    tree = load_tree(project_path(args.project_dir))
    print(json.dumps(select_wave(tree, args.num_evolved, args.num_seed), ensure_ascii=False, indent=2))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    proj_dir = project_path(args.project_dir)
    tree = load_tree(proj_dir)
    seeds = tree.get("seed_pool") or []
    evols = tree.get("evolved_pool") or []
    all_items = seeds + evols
    counts: dict[str, int] = {}
    for x in all_items:
        st = str(x.get("status") or "unknown")
        counts[st] = counts.get(st, 0) + 1
    summary = {
        "project": tree.get("project"),
        "current_round": tree.get("current_round"),
        "limitations_count": len(tree.get("limitations") or []),
        "seed_pool_count": len(seeds),
        "evolved_pool_count": len(evols),
        "status_breakdown": counts,
        "selected_best_id": tree.get("selected_best_id"),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Manage ScientistTwo-style Dual-Pool Hypothesis Tree")
    sub = p.add_subparsers(dest="subcmd", required=True)

    s_in = sub.add_parser("init", help="Initialize HYPOTHESIS_TREE.json")
    s_in.add_argument("--project-dir", default=".")
    s_in.add_argument("--max-engineer-rounds", type=int, default=2)
    s_in.add_argument("--max-evolution-rounds", type=int, default=4)
    s_in.add_argument("--target-winners", type=int, default=3)
    s_in.add_argument("--force", action="store_true")
    s_in.set_defaults(func=cmd_init)

    s_lm = sub.add_parser("add-limitation", help="Record a verified baseline limitation")
    s_lm.add_argument("--project-dir", default=".")
    s_lm.add_argument("--id", default=None)
    s_lm.add_argument("--title", required=True)
    s_lm.add_argument("--mechanism", required=True)
    s_lm.add_argument("--verified", action="store_true")
    s_lm.set_defaults(func=cmd_add_limitation)

    s_sd = sub.add_parser("add-seed", help="Add a novelty-scored seed hypothesis to H_0")
    s_sd.add_argument("--project-dir", default=".")
    s_sd.add_argument("--id", default=None)
    s_sd.add_argument("--title", required=True)
    s_sd.add_argument("--hypothesis", required=True)
    s_sd.add_argument("--novelty", type=float, default=7.0, help="Novelty score 1-10")
    s_sd.add_argument("--limitations", nargs="*", default=[])
    s_sd.add_argument("--refs", nargs="*", default=[])
    s_sd.set_defaults(func=cmd_add_seed)

    s_ev = sub.add_parser("add-evolved", help="Add a trace-evolved hypothesis to I_k")
    s_ev.add_argument("--project-dir", default=".")
    s_ev.add_argument("--id", default=None)
    s_ev.add_argument("--round", type=int, default=1)
    s_ev.add_argument("--parents", nargs="*", default=[])
    s_ev.add_argument("--title", required=True)
    s_ev.add_argument("--hypothesis", required=True)
    s_ev.add_argument("--rationale", required=True)
    s_ev.set_defaults(func=cmd_add_evolved)

    s_vd = sub.add_parser("verdict", help="Record tri-state critic verdict (good / engineer / bad / pruned_in_ablation)")
    s_vd.add_argument("--project-dir", default=".")
    s_vd.add_argument("--id", required=True)
    s_vd.add_argument("--stage", choices=["subset", "full"], default=None)
    s_vd.add_argument("--verdict", choices=["good", "engineer", "bad", "pruned_in_ablation"], required=True)
    s_vd.add_argument("--exp-id", default="")
    s_vd.add_argument("--metric", default="")
    s_vd.add_argument("--feedback", required=True)
    s_vd.add_argument("--select-best", action="store_true")
    s_vd.set_defaults(func=cmd_verdict)

    s_nw = sub.add_parser("next-wave", help="Select next balanced exploration+exploitation wave")
    s_nw.add_argument("--project-dir", default=".")
    s_nw.add_argument("--num-evolved", type=int, default=1)
    s_nw.add_argument("--num-seed", type=int, default=1)
    s_nw.set_defaults(func=cmd_next_wave)

    s_st = sub.add_parser("status", help="Show HYPOTHESIS_TREE.json summary")
    s_st.add_argument("--project-dir", default=".")
    s_st.set_defaults(func=cmd_status)

    args = p.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
