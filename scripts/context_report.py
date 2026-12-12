#!/usr/bin/env python3
"""Preview an estimate or summarize numeric context metrics for just one project."""
from __future__ import annotations
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

from ar_config import HUB_ROOT, project_path
from research_state import read

sys.path.insert(0, str(HUB_ROOT / "mcp"))
import astra_context as windows
from astra_runtime import jobs_dir, project_root


def summary(project):
    rows = []
    for path in jobs_dir().glob("*/state.json"):
        if path.is_symlink() or path.parent.is_symlink():
            continue
        try:
            job = read(path, {})
            plan = job.get("context")
            if job.get("project") == str(project) and plan:
                rows.append((job, plan))
        except (ValueError, OSError, AttributeError):
            continue
    result = {"jobs": len(rows)}
    result["roles"] = dict(Counter(j.get("research_role", "manual") for j, _ in rows))
    from research_state import state_dir
    history = read(state_dir(project) / "collaboration.json", [])
    result["coalesced_extra_rows"] = sum(max(0,(h.get("added_rows") or 0)-1) for h in history)
    result["evidence_hits"] = dict(Counter(x["tool"] for j,_ in rows for x in j.get("reads",[]) if x.get("hits")))
    result["measured_cached_tokens"] = sum(p.get("turn_usage",{}).get("cached_input_tokens",0) for _,p in rows)
    result["decisions"] = dict(Counter(h["decision"] for h in history if h.get("decision")))
    for key in ("profile", "verification", "suggested", "observed_effective"):
        result[key] = dict(Counter(str(p.get(key) or "unknown") for _, p in rows))
    result["measured_turns"] = sum("input_tokens" in p.get("turn_usage", {}) for _, p in rows)
    result["measured_input_tokens"] = sum(p.get("turn_usage", {}).get("input_tokens", 0) for _, p in rows)
    result["compactions_known"] = sum("compactions" in p for _, p in rows)
    result["compactions"] = sum(p.get("compactions", 0) for _, p in rows)
    result["retries"] = sum(j.get("attempt", 1) - 1 for j, _ in rows)
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project-dir", required=True, type=Path)
    ap.add_argument("--profile", choices=windows.PROFILES)
    ap.add_argument("--model", default="gpt-6.3-astra")
    ap.add_argument("--evidence-tokens", type=int, default=0)
    ap.add_argument("--joint", action="store_true", help="Evidence must fit in one comparison")
    args = ap.parse_args()
    try:
        directory = project_path(args.project_dir)
        if not directory.is_dir():
            ap.error("project directory does not exist")
        project = project_root(directory)
    except ValueError as exc:
        ap.error(str(exc))
    fields = {
        "context_budget": {"requires_joint_context": args.joint, "evidence": {"other": args.evidence_tokens}}
    }
    if args.profile:
        fields["context_profile"] = args.profile
    try:
        preview = windows.decide(fields, args.model, "", project, project)
    except ValueError as exc:
        ap.error(str(exc))
    print(
        json.dumps(dict(policy=windows.policy(project), preview=preview, history=summary(project)), indent=2)
    )


if __name__ == "__main__":
    main()
