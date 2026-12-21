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


def evaluate_goal(
    goal_path: Path, conversation_id: str = "", last_user_input: str = ""
) -> str | None:
    goal_path = project_path(goal_path)
    p = goal_path.parent
    if p.name == "auto-research" and p.parent.name == "state":
        p = p.parent.parent
    if control_path(p, GOAL) != goal_path:
        raise ValueError("Unexpected goal location")
    g = read(goal_path)
    if not g.get("active") or g.get("paused"):
        return None
    retired_ids = {
        str(h.get("conversation_id") or "").strip()
        for h in (g.get("handoff_history") or [])
        if isinstance(h, dict) and h.get("conversation_id")
    }
    if conversation_id and conversation_id in retired_ids and g.get("conversation_id") != conversation_id:
        log_event("retired_generation", f"Retired generation {conversation_id}; active owner is {g.get('conversation_id')}")
        return None
    if g.get("conversation_id") and g["conversation_id"] != conversation_id:
        log_event("not_owner", "Project bound to another active generation (use session_handoff.py claim/takeover)")
        return None
    pending_ho = g.get("pending_handoff")
    if (
        isinstance(pending_ho, dict)
        and pending_ho.get("rotation_scheduled")
        and pending_ho.get("from_conversation_id") == conversation_id
    ):
        log_event("rotation_scheduled", f"Allowing retiring generation {conversation_id} to stop for scheduled tmux handoff")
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

    notice = notify(p, submit=False)
    action = (
        control(p)["action"] if control_path(p, "HYPOTHESIS_TREE.json").exists() else "inspect"
    )
    if action == "harvest":
        instructions = "请默认使用中文汇报推进：仅收割已批准队列任务并保持唤醒定时器；调用 finish-queue 前须确认 outstanding=0、写入结论并记录 Astra 决策，严禁触碰盲测集。"
    elif action in ("wait", "collect"):
        instructions = "请默认使用中文汇报推进：优先处理并回收在途验证/后台任务结果，严禁重复投递。"
    elif action == "stop":
        instructions = "请默认使用中文汇报推进：停止新探索，撰写有界结论或负结果总结，不再投递新实验。"
    else:
        instructions = "请默认使用中文汇报推进：运行 hypothesis_ctl.py next-wave，严格按调度器与项目约束继续。"
    health_note = ""
    if conversation_id:
        try:
            from session_handoff import check_context_health

            health = check_context_health(conversation_id, g, last_user_input=last_user_input)
            # STRICT GATE: Only emit auto-handoff prompts when /goal unattended mode is genuinely active!
            if health["goal_mode_active"]:
                if health["auto_handoff_due"] and not g.get("pending_handoff"):
                    if health["auto_relay"] and not os.environ.get("TMUX"):
                        health_note = (
                            f" [CONTEXT_RED: {health['total_mb']}MB / {health['step_count']}步 / 已运行{health['age_hours']}h] "
                            f"已满足 /goal 长期运行自动换代条件：请在当前波次后台任务提交完毕且 git 干净的检查点执行 "
                            f"`python3 {HUB_ROOT}/scripts/session_handoff.py auto-relay --project-dir {p} --memo \"<中文战术交接备忘>\"` 自动完成中文代际交接。"
                        )
                    else:
                        health_note = (
                            f" [CONTEXT_RED: {health['total_mb']}MB / {health['step_count']}步 / 已运行{health['age_hours']}h] "
                            f"已满足 /goal 长期运行自动换代条件：请在干净检查点执行 "
                            f"`python3 {HUB_ROOT}/scripts/session_handoff.py rotate-tmux --project-dir {p} --memo \"<中文战术交接备忘>\"` 自动完成中文原地换代。"
                        )
                elif health["zone"] == "yellow" and (health["age_hours"] is None or health["age_hours"] >= 8.0):
                    health_note = (
                        f" [CONTEXT_YELLOW: {health['total_mb']}MB / 已运行{health['age_hours']}h — "
                        f"当前无需交接，待满 {health['min_handoff_hours']}h 冷却期且达红线后再在阶段边界换代]"
                    )
        except Exception:
            pass
    return f"[Auto Research v3] {g.get('current_phase') or g.get('objective')} / {action}. {instructions} {notice}{health_note}"


def main() -> int:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            sys.stdout.write(json.dumps({"decision": "stop"}) + "\n")
            return 0
        try:
            payload: dict[str, Any] = json.loads(raw)
        except Exception:
            sys.stdout.write(json.dumps({"decision": "stop"}) + "\n")
            return 0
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
        last_user_input = str(payload.get("lastUserInput") or "")
        goal_file = find_goal_file(cwd, ws_paths, conv_id, prof.workspace_root)
        if goal_file is None:
            sys.stdout.write(json.dumps({"decision": "stop"}) + "\n")
            return 0

        reason = evaluate_goal(goal_file, conv_id, last_user_input=last_user_input)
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
        log_event("error_check", f"{type(exc).__name__}: {exc}")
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
