#!/usr/bin/env python3
"""Append, query, or summarize structured Auto Research trials in EXPERIMENTS.tsv.

Dual-Schema Seamless Compatibility (v1 <-> v2):
- Automatically detects existing 10-column v1 `EXPERIMENTS.tsv` files (e.g., live in-flight projects)
  and appends valid 10-column rows without breaking active parsers or causing column drift.
- Uses the 13-column v2 multi-fidelity schema (`tier`, `parent_id`, `round_idx`) on newly initialized
  v2 projects or projects upgraded via `scripts/migrate_project_v2.py --upgrade-tsv`.
"""

from __future__ import annotations

import argparse
from research_state import atomic, exclusive, digest, fingerprint, save, read, state_dir, version, GOAL
import collections
import datetime as dt
import re
import subprocess
from pathlib import Path
from typing import Any

from ar_config import project_path

HEADER_V1 = [
    "timestamp",
    "exp_id",
    "git_sha",
    "actor",
    "hypothesis",
    "config_summary",
    "primary_metric",
    "guardrail_metrics",
    "decision",
    "notes",
]

HEADER_V2 = [
    "timestamp",
    "exp_id",
    "tier",
    "parent_id",
    "round_idx",
    "git_sha",
    "actor",
    "hypothesis",
    "config_summary",
    "primary_metric",
    "guardrail_metrics",
    "decision",
    "notes",
]

VALID_TIERS = ["baseline_sub", "baseline_full", "subset", "full", "ablation", "rebuttal"]
VALID_DECISIONS = [
    "keep",
    "good",
    "engineer",
    "discard",
    "bad",
    "pruned_in_ablation",
    "investigate",
    "baseline",
]


def clean_cell(val: Any) -> str:
    s = str(val if val is not None else "")
    return " ".join(s.replace("\t", " ").splitlines()).strip() or "-"


def detect_git_sha(project_dir: Path) -> str:
    try:
        r = subprocess.run(
            ["git", "-C", str(project_dir), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if r.returncode == 0 and r.stdout.strip():
            dirty = subprocess.run(
                ["git", "-C", str(project_dir), "status", "--porcelain"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            suffix = "-dirty" if dirty.returncode == 0 and dirty.stdout.strip() else ""
            return r.stdout.strip() + suffix
    except Exception:
        pass
    return "no-git"


def parse_ledger(tsv_path: Path) -> tuple[list[str], list[dict[str, str]]]:
    tsv_path = project_path(tsv_path)
    if not tsv_path.is_file():
        return [], []
    lines = [ln for ln in tsv_path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not lines:
        return [], []
    hdr = lines[0].split("\t")
    rows: list[dict[str, str]] = []
    for ln in lines[1:]:
        cols = ln.split("\t")
        rec = {hdr[i]: (cols[i] if i < len(cols) else "-") for i in range(len(hdr))}
        rows.append(rec)
    return hdr, rows


def legacy_tags(rec: dict[str, str]) -> dict[str, str]:
    """Recover the v2 fields embedded by the 10-column compatibility writer."""
    prefix = re.match(r"^\[([^\]]+)\]", rec.get("notes", ""))
    if not prefix:
        return {}
    return dict(part.split("=", 1) for part in prefix[1].split(", ") if "=" in part)


def infer_tier_from_v1_row(rec: dict[str, str]) -> str:
    tier = legacy_tags(rec).get("tier")
    if tier in VALID_TIERS:
        return tier
    dec = rec.get("decision", "").lower()
    blob = f"{rec.get('exp_id', '')} {rec.get('hypothesis', '')} {rec.get('config_summary', '')} {rec.get('notes', '')}".lower()
    if dec == "baseline" or "baseline" in rec.get("exp_id", "").lower():
        return "baseline_full"
    if "[tier=" in blob:
        for t in VALID_TIERS:
            if f"[tier={t}" in blob or f"tier={t}" in blob:
                return t
    if any(k in blob for k in ("ablation", "loo_", "_loo", "leave-one-out", "wo_")):
        return "ablation"
    if "rebuttal" in blob:
        return "rebuttal"
    if any(k in blob for k in ("subset", "smoke", "mini", "pilot", "stage4a_probe")):
        return "subset"
    return "full"


def show_ledger(tsv_path: Path, filter_tier: str | None = None) -> int:
    if not tsv_path.is_file():
        print(f"No EXPERIMENTS.tsv found at {tsv_path}")
        return 1
    hdr, rows = parse_ledger(tsv_path)
    print(f"[HDR ({len(hdr)} cols)] " + "\t".join(hdr))
    shown = 0
    for idx, rec in enumerate(rows, start=1):
        tier = rec.get("tier") or infer_tier_from_v1_row(rec)
        if filter_tier and tier != filter_tier:
            continue
        shown += 1
        vals = [rec.get(k, "-") for k in hdr]
        print(f"[#{idx:02d}] " + "\t".join(vals))
    if filter_tier:
        print(f"(Matched {shown}/{len(rows)} row(s) for tier={filter_tier})")
    return 0


def summarize_ledger(tsv_path: Path) -> int:
    if not tsv_path.is_file():
        print(f"No EXPERIMENTS.tsv found at {tsv_path}")
        return 1
    hdr, rows = parse_ledger(tsv_path)
    schema_ver = "v2 (13-col multi-fidelity)" if "tier" in hdr else "v1 (10-col legacy-compatible)"
    by_tier: dict[str, int] = collections.Counter()
    by_dec: dict[str, int] = collections.Counter()
    full_good: list[str] = []
    for rec in rows:
        t = rec.get("tier") or infer_tier_from_v1_row(rec)
        d = rec.get("decision", "-")
        by_tier[t] += 1
        by_dec[d] += 1
        if t == "full" and d in ("keep", "good"):
            full_good.append(rec.get("exp_id", "?"))
    print(f"=== Experiment Ledger Funnel Summary ({tsv_path}) ===")
    print(f"Schema       : {schema_ver}")
    print(f"Total Trials : {len(rows)}")
    print(f"By Tier      : {dict(by_tier)}")
    print(f"By Decision  : {dict(by_dec)}")
    print(f"Full Winners : {len(full_good)} ({', '.join(full_good[-8:]) if full_good else 'none'})")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Log, filter, or summarize Auto Research experiments in EXPERIMENTS.tsv")
    parser.add_argument("--project-dir", default=".", help="Path to the experiment project root")
    parser.add_argument("--show", action="store_true", help="Print EXPERIMENTS.tsv rows and exit")
    parser.add_argument("--summary", action="store_true", help="Print multi-fidelity funnel statistics and exit")
    parser.add_argument("--filter-tier", choices=VALID_TIERS, default=None, help="Filter rows by tier when using --show")
    parser.add_argument("--exp-id", help="Short experiment identifier, e.g. exp01")
    parser.add_argument("--tier", choices=VALID_TIERS, default="full", help="Evaluation fidelity/stage tier (default: full)")
    parser.add_argument("--parent-id", default="-", help="Parent experiment or seed hypothesis ID (e.g. seed_01 or exp03)")
    parser.add_argument("--round", type=int, default=0, help="Evolutionary discovery round index (default: 0)")
    parser.add_argument("--git-sha", default="", help="Git commit SHA (auto-detected if omitted)")
    parser.add_argument("--actor", default="carbon", help="Primary author/model (e.g., carbon, astra, carbon+astra)")
    parser.add_argument("--hypothesis", help="Falsifiable hypothesis tested in this run")
    parser.add_argument("--config", default="-", help="Key hyperparameters / data slice summary")
    parser.add_argument("--metric", help="Primary metric result, e.g. val_wer=11.82%")
    parser.add_argument("--guardrails", default="ok", help="Guardrail / multi-dataset metrics summary")
    parser.add_argument("--decision", choices=VALID_DECISIONS, default="investigate")
    parser.add_argument("--notes", default="-", help="Short conclusion or follow-up pointer")
    parser.add_argument("--run-id", help="Distinct execution attempt for this comparison")
    parser.add_argument("--seed")
    parser.add_argument("--gpu-hours", type=float)
    parser.add_argument("--evidence-file", action="append", default=[], help="Relative metric/config/manifest file to hash")
    args = parser.parse_args()

    proj_dir = project_path(args.project_dir)
    if not (args.summary or args.show) and (proj_dir / "EXPERIMENTS.tsv").is_symlink():
        raise ValueError("Use a project with a regular ledger")
    tsv_path = project_path(proj_dir / "EXPERIMENTS.tsv", write=not (args.summary or args.show))

    if args.summary:
        return summarize_ledger(tsv_path)
    if args.show:
        return show_ledger(tsv_path, args.filter_tier)

    if not args.exp_id or not args.hypothesis or not args.metric:
        parser.error("--exp-id, --hypothesis, and --metric are required unless --show or --summary is passed.")

    with exclusive(state_dir(proj_dir) / ".ledger.lock"):
        code = append_trial(proj_dir, tsv_path, args)
    from research_cycle import notify
    notice = notify(proj_dir)
    if notice:
        print(notice)
    return code


def append_trial(proj_dir, tsv_path, args):
    if not tsv_path.exists():
        tsv_path.write_text("\t".join(HEADER_V2) + "\n", encoding="utf-8")
        hdr = HEADER_V2
    else:
        hdr, _ = parse_ledger(tsv_path)
        if not hdr:
            tsv_path.write_text("\t".join(HEADER_V2) + "\n", encoding="utf-8")
            hdr = HEADER_V2

    if hdr not in (HEADER_V1, HEADER_V2):
        parser.error("Unknown EXPERIMENTS.tsv header. Refusing to append a mismatched row.")

    sha = args.git_sha.strip() or detect_git_sha(proj_dir)
    ts = dt.datetime.now().isoformat(timespec="seconds")

    if hdr == HEADER_V2:
        row = [
            ts,
            clean_cell(args.exp_id),
            clean_cell(args.tier),
            clean_cell(args.parent_id),
            clean_cell(args.round),
            clean_cell(sha),
            clean_cell(args.actor),
            clean_cell(args.hypothesis),
            clean_cell(args.config),
            clean_cell(args.metric),
            clean_cell(args.guardrails),
            clean_cell(args.decision),
            clean_cell(args.notes),
        ]
    else:
        # Seamless v1 10-column compatibility for live running projects!
        meta_tags: list[str] = []
        if args.tier and args.tier != "full":
            meta_tags.append(f"tier={args.tier}")
        if args.parent_id and args.parent_id != "-":
            meta_tags.append(f"parent={args.parent_id}")
        if args.round:
            meta_tags.append(f"round={args.round}")
        note_str = clean_cell(args.notes)
        if meta_tags:
            tag_prefix = "[" + ", ".join(meta_tags) + "]"
            note_str = f"{tag_prefix} {note_str}" if note_str != "-" else tag_prefix
        row = [
            ts,
            clean_cell(args.exp_id),
            clean_cell(sha),
            clean_cell(args.actor),
            clean_cell(args.hypothesis),
            clean_cell(args.config),
            clean_cell(args.metric),
            clean_cell(args.guardrails),
            clean_cell(args.decision),
            clean_cell(note_str),
        ]

    if hdr not in (HEADER_V1, HEADER_V2) or len(row) != len(hdr):
        raise ValueError("Unknown ledger format")
    if not args.exp_id.strip() or clean_cell(args.exp_id) != args.exp_id:
        raise ValueError("Invalid experiment ID")
    existing = tsv_path.read_text(encoding="utf-8")
    matches = [line.split("\t") for line in existing.splitlines() if line.split("\t")[1:2] == [args.exp_id]]
    if matches and (len(matches) != 1 or matches[0][1:] != row[1:]):
        raise ValueError(f"Conflicting experiment ID: {args.exp_id}")
    files = {name: fingerprint(proj_dir / name) for name in args.evidence_file}
    if None in files.values():
        raise ValueError("Missing evidence file")
    record = dict(experiment=dict(zip(hdr[1:], row[1:])), goal=version(read(project_path(proj_dir / GOAL), {})),
                  run_id=args.run_id or args.exp_id, seed=args.seed, gpu_hours=args.gpu_hours, files=files)
    path = state_dir(proj_dir) / "attempts" / (digest([args.exp_id,record["run_id"]]) + ".json")
    prior = read(path)
    if prior and prior != record:
        raise ValueError("Attempt already registered with different evidence")
    if not prior:
        save(path, record)
    if matches:
        print(f"Already logged {args.exp_id}")
        return 0
    if tsv_path.is_symlink():
        raise ValueError("Use a project with a regular ledger")
    atomic(tsv_path, existing.rstrip("\n") + "\n" + "\t".join(row) + "\n")

    print(f"Logged {args.exp_id} [tier={args.tier}, decision={args.decision}] ({sha}) -> {tsv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
