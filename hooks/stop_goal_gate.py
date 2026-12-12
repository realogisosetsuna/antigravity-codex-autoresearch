#!/usr/bin/env python3
"""Owner-scoped single-policy research completion and handoff gate."""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any

HUB_ROOT = Path(
    os.environ.get("AUTO_RESEARCH_HOME") or Path(__file__).resolve().parents[1]
).resolve()
sys.path.insert(0, str(HUB_ROOT / "scripts"))
from research_state import read, snapshot

from ar_config import get_runtime_profile, project_path, control_path
from research_state import bound_project, GOAL

PROJECTS_DIR = HUB_ROOT / "projects"
from research_state import private_root
LOG_FILE = private_root() / "logs" / "hooks.log"


def log_event(decision: str, reason: str) -> None:
    try:
        LOG_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        ts = dt.datetime.now().isoformat(timespec="seconds")
        fd = os.open(LOG_FILE, os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(f"{ts}\tStop\t{decision}\t{reason}\n")
    except Exception:
        pass


def find_goal_file(cwd: Path, workspace_paths: list[str], conversation_id: str, ws_root: Path) -> Path | None:
    stop_roots = {Path(p).resolve(strict=False) for p in workspace_paths if p}
    stop_roots.add(ws_root)
    stop_roots.add(HUB_ROOT)

    cur = cwd.resolve(strict=False)
    for _ in range(12):
        candidate = control_path(cur, GOAL)
        if candidate.is_file():
            return candidate
        if cur in stop_roots or cur.parent == cur or cur == ws_root:
            break
        cur = cur.parent

    if cur in (ws_root, HUB_ROOT) and conversation_id:
        bound = bound_project(conversation_id)
        if bound:
            return control_path(bound, GOAL)
    if cur in stop_roots and PROJECTS_DIR.is_dir():
        conv_matches: list[Path] = []
        unclaimed_active: list[Path] = []
        for gp in sorted(PROJECTS_DIR.glob("*/RESEARCH_GOAL.json")):
            try:
                cfg = json.loads(project_path(gp).read_text(encoding="utf-8"))
            except Exception:
                continue
            if not cfg.get("active", False):
                continue
            bound_cid = str(cfg.get("conversation_id") or "").strip()
            if conversation_id and bound_cid == conversation_id:
                conv_matches.append(gp)
            elif not bound_cid and not cfg.get("completed", False):
                unclaimed_active.append(gp)
        if conv_matches:
            return max(conv_matches, key=lambda p: p.stat().st_mtime)
        if len(unclaimed_active) == 1:
            return unclaimed_active[0]

    return None


def evaluate_goal(goal_path: Path, conversation_id: str = "") -> str | None:
    goal_path = project_path(goal_path)
    p = goal_path.parent
    if p.name == "auto-research" and p.parent.name == "state":
        p = p.parent.parent
    if control_path(p, GOAL) != goal_path:
        raise ValueError("Unexpected goal location")
    g = read(goal_path)
    if not g.get("active") or g.get("paused"):
        return None
    if g.get("conversation_id") and g["conversation_id"] != conversation_id:
        log_event("not_owner", "No handoff between conversations")
        return None
    status = snapshot(p, record=True)
    if g.get("completed"):
        if status["candidate_ready"]:
            return None
        return (
            "[Auto Research] Sign-off blocked. Reopen only to reconcile evidence and the current "
            "decision. No automatic retraining or blind evaluation. "
            + ", ".join(status["concerns"])
        )
    from research_cycle import notify
    from hypothesis_ctl import control

    notice = notify(p)
    action = (
        control(p)["action"] if control_path(p, "HYPOTHESIS_TREE.json").exists() else "inspect"
    )
    if action == "harvest":
        instructions = "Harvest only approved jobs. Preserve wakeups. Before finish-queue record outstanding=0, a conclusion and the Astra decision. Never open sealed data."
    elif action in ("wait", "collect"):
        instructions = "Resolve pending results first. Preserve background work. Do not duplicate dispatch."
    elif action == "stop":
        instructions = "Stop discovery. Write a bounded conclusion or negative result. No new experiments."
    else:
        instructions = "Use hypothesis_ctl.py next-wave. Follow the scheduler and current constraints."
    return f"[Auto Research v3] {g.get('current_phase') or g.get('objective')} / {action}. {instructions} {notice}"


def main() -> int:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            sys.stdout.write(json.dumps({"decision": "stop"}) + "\n")
            return 0
        payload: dict[str, Any] = json.loads(raw)
        term_reason = str(payload.get("terminationReason") or "")
        cont_active = bool(payload.get("continuationActive", False))

        if term_reason != "NO_TOOL_CALL" or cont_active:
            sys.stdout.write(json.dumps({"decision": "stop"}) + "\n")
            return 0

        prof = get_runtime_profile()
        cwd = Path(str(payload.get("cwd") or prof.workspace_root))
        try:
            cwd = project_path(cwd)
        except ValueError:
            print(json.dumps({"decision": "stop"}))
            return 0
        ws_paths = [str(p) for p in (payload.get("workspacePaths") or [])]
        conv_id = str(payload.get("conversationId") or "").strip()
        goal_file = find_goal_file(cwd, ws_paths, conv_id, prof.workspace_root)
        if goal_file is None:
            sys.stdout.write(json.dumps({"decision": "stop"}) + "\n")
            return 0

        reason = evaluate_goal(goal_file, conv_id)
        if reason:
            log_event("continue", reason)
            sys.stdout.write(
                json.dumps(
                    {"decision": "continue", "reason": reason}, ensure_ascii=False
                )
                + "\n"
            )
        else:
            sys.stdout.write(json.dumps({"decision": "stop"}) + "\n")
        sys.stdout.flush()
        return 0
    except Exception as exc:
        log_event("error_check", type(exc).__name__)
        sys.stdout.write(
            json.dumps(
                {
                    "decision": "continue",
                    "reason": "Evidence verification failed. Inspect project_doctor. No training or sign-off.",
                }
            )
            + "\n"
        )
        sys.stdout.flush()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
