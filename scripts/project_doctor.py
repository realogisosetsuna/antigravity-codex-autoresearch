#!/usr/bin/env python3
"""Compare the current contract against signed evidence. Writes only to private state with --record or --bind-session."""
import argparse
import json
import sys
from pathlib import Path

from ar_config import project_path
from research_state import HUB_ROOT, GOAL, snapshot, state_dir

sys.path.insert(0, str(HUB_ROOT / "hooks"))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project-dir", type=Path, default=Path.cwd())
    p.add_argument("--record", action="store_true")
    for k in ("decision", "reason", "next-test", "budget"):
        p.add_argument("--" + k)
    p.add_argument("--bind-session", help="Register an existing project owner for a hub-launched client")
    a = p.parse_args()
    d = project_path(a.project_dir)
    if any([a.decision, a.reason, a.next_test, a.budget]) and not (a.record and a.decision and a.reason):
        p.error("decisions require --record, --decision and --reason")
    event = {
        k: v for k, v in vars(a).items() if k not in ("project_dir", "record") and v
    }
    if a.bind_session:
        from research_state import bind_project
        bind_project(d, a.bind_session)
    result = snapshot(d, a.record, event or None)
    print(
        json.dumps(
            dict(result, private_state=str(state_dir(d))), indent=2, ensure_ascii=False
        )
    )


if __name__ == "__main__":
    main()
