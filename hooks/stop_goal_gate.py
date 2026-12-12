#!/usr/bin/env python3
"""Antigravity Stop hook gatekeeper for autonomous Auto Research runs (v1 + v2 CoE Quality Gates).

Backward Compatibility Guarantee:
- Existing v1 `RESEARCH_GOAL.json` projects (without `quality_gates` or `min_full_good_experiments`)
  behave 100% identically to v1: once `completed: true` is set, the hook allows stopping cleanly.
- When optional v2 ScientistTwo quality gates ARE enabled in `RESEARCH_GOAL.json` (`quality_gates`),
  the hook verifies that evaluation locks, attribution ablations, peer-review scores, and 4-pillar
  CoE integrity audits genuinely pass on disk—even if the agent attempted to set `completed: true` early!
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any

HUB_ROOT = Path(os.environ.get("AUTO_RESEARCH_HOME") or Path(__file__).resolve().parents[1]).resolve()
sys.path.insert(0, str(HUB_ROOT / "scripts"))
from research_state import mode, issues, ledger_info, read, AUDIT, snapshot
from lock_eval_protocol import LOCK_FILENAME, verify_lock_data  # noqa: E402
from log_experiment import infer_tier_from_v1_row, parse_ledger  # noqa: E402

USER_HOME = Path.home().resolve()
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


def find_goal_file(cwd: Path, workspace_paths: list[str], conversation_id: str) -> Path | None:
    stop_roots = {Path(p).resolve(strict=False) for p in workspace_paths if p}
    stop_roots.add(USER_HOME)

    cur = cwd.resolve(strict=False)
    for _ in range(12):
        candidate = cur / "RESEARCH_GOAL.json"
        if candidate.is_file():
            return candidate
        if cur in stop_roots or cur.parent == cur:
            break
        cur = cur.parent

    if cur in (USER_HOME, HUB_ROOT) and PROJECTS_DIR.is_dir():
        conv_matches: list[Path] = []
        unclaimed_active: list[Path] = []
        for gp in sorted(PROJECTS_DIR.glob("*/RESEARCH_GOAL.json")):
            try:
                cfg = json.loads(gp.read_text(encoding="utf-8"))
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


def check_v2_quality_gates(proj_dir: Path, cfg: dict[str, Any]) -> list[str]:
    gates = cfg.get("quality_gates") or {}
    unmet: list[str] = []

    min_full_good = int(cfg.get("min_full_good_experiments") or 0)
    if min_full_good > 0:
        hdr, rows = parse_ledger(proj_dir / "EXPERIMENTS.tsv")
        full_good = [
            r for r in rows
            if (r.get("tier") or infer_tier_from_v1_row(r)) == "full" and r.get("decision") in ("keep", "good")
        ]
        if len(full_good) < min_full_good:
            unmet.append(f"logged {len(full_good)}/{min_full_good} required full-benchmark `keep/good` winners")

    if gates.get("require_eval_lock_verify", False):
        lp = proj_dir / LOCK_FILENAME
        if not lp.is_file():
            unmet.append(f"`{LOCK_FILENAME}` is required (`require_eval_lock_verify=true`) but missing")
        else:
            ok, issues = verify_lock_data(proj_dir, json.loads(lp.read_text(encoding="utf-8")))
            if not ok:
                unmet.append(f"evaluation protocol lock failed verification ({issues[0]})")

    if gates.get("require_ablation_attribution", False):
        ab_rep = proj_dir / "runs" / "ablation_attribution_report.json"
        if not ab_rep.is_file():
            unmet.append("missing `runs/ablation_attribution_report.json` (run `workflows/ablation_attribution_critic.py`)")
        else:
            ab_data = json.loads(ab_rep.read_text(encoding="utf-8"))
            if ab_data.get("verdict") != "clean":
                unmet.append(f"ablation attribution verdict is `{ab_data.get('verdict')}` (must be `clean` after pruning redundant modules)")

    if gates.get("require_peer_review", False):
        pr_rep = proj_dir / "runs" / "peer_review_report.json"
        min_score = float(gates.get("min_review_score") or 7.5)
        if not pr_rep.is_file():
            unmet.append("missing `runs/peer_review_report.json` (run `workflows/peer_review_rebuttal_loop.py`)")
        else:
            pr_data = json.loads(pr_rep.read_text(encoding="utf-8"))
            avg_s = float(pr_data.get("avg_score") or 0.0)
            m_dec = str(pr_data.get("meta_decision") or "")
            if avg_s < min_score or m_dec != "Accept":
                unmet.append(
                    f"simulated peer-review has avg_score={avg_s:.2f} (need >={min_score}) and meta_decision=`{m_dec}` "
                    "(run supplementary rebuttal experiments before finalizing)"
                )

    if gates.get("require_integrity_audit", False):
        ia_rep = proj_dir / "runs" / "integrity_audit_report.json"
        if not ia_rep.is_file():
            unmet.append("missing `runs/integrity_audit_report.json` (run `scripts/integrity_audit.py --online`)")
        else:
            ia_data = json.loads(ia_rep.read_text(encoding="utf-8"))
            if not ia_data.get("passed", False):
                unmet.append("4-pillar CoE Integrity Audit (`runs/integrity_audit_report.json`) has `passed=false`")

    return unmet


def legacy_evaluate(goal_path: Path) -> str | None:
    cfg = json.loads(goal_path.read_text(encoding="utf-8"))
    if not cfg.get("active", False):
        return None

    proj_dir = goal_path.parent
    v2_unmet = check_v2_quality_gates(proj_dir, cfg)

    # If `completed: true` is set AND all enabled v2 quality gates (if any) are satisfied, allow stop!
    if cfg.get("completed", False) and not v2_unmet:
        return None

    unmet: list[str] = []
    min_exps = int(cfg.get("min_experiments") or 0)
    if min_exps > 0:
        _, rows = parse_ledger(proj_dir / "EXPERIMENTS.tsv")
        done_exps = len(rows)
        if done_exps < min_exps:
            unmet.append(f"`EXPERIMENTS.tsv` logged {done_exps}/{min_exps} required experiments")

    for rel in cfg.get("required_files") or []:
        fp = proj_dir / str(rel)
        if not fp.exists() or (fp.is_file() and fp.stat().st_size == 0):
            unmet.append(f"required deliverable `{rel}` is missing or empty")

    unmet.extend(v2_unmet)
    objective = str(cfg.get("objective") or "See RESEARCH_PLAN.md").strip()

    if unmet:
        details = "; ".join(unmet)
        return (
            f"[Auto-Research Goal Gate] Active research goal in `{goal_path}` is not yet satisfied ({details}). "
            f"Objective: {objective}. Continue the scientific loop (Subset -> Full-Set -> Ablation Attribution -> "
            f"Peer-Review Rebuttal / CoE Integrity Audit as configured). Once all criteria genuinely pass, set "
            f"`\"completed\": true` in `{goal_path}`."
        )

    return (
        f"[Auto-Research Goal Gate] `{goal_path}` still has `\"active\": true` and `\"completed\": false` "
        f"(Objective: {objective}). Verify that all acceptance criteria in `RESEARCH_PLAN.md` and `{goal_path}` "
        f"are genuinely satisfied; if more experiments are needed, run them now, otherwise set `\"completed\": true` "
        f"in `{goal_path}` and present the final summary."
    )


def evaluate_goal(goal_path: Path, conversation_id: str = "") -> str | None:
    project = goal_path.parent
    cfg = read(goal_path)
    selected = mode(project, cfg)
    legacy = legacy_evaluate(goal_path)
    if selected == "legacy":
        return legacy
    bound = cfg.get("conversation_id")
    mismatch = bool(bound and bound != conversation_id)
    if selected == "shadow":
        try:
            snapshot(project, legacy, record=True)
        except Exception as exc:
            log_event("shadow_error", type(exc).__name__)
        return legacy
    if mismatch:
        log_event("not_owner", "No automatic handoff between conversations")
        return None
    if not cfg.get("active"):
        return None
    from research_cycle import notify
    notice = notify(project)
    if notice:
        return notice
    missing = issues(project, cfg, ledger_info(project), read(project / AUDIT, {}))
    if missing:
        return ("[Auto-Research] Pending verification. Reconcile the current goal and evidence before "
                "sign-off. Do not automatically repeat training or blind evaluation. " + ", ".join(missing))
    return legacy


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

        cwd = Path(str(payload.get("cwd") or USER_HOME))
        ws_paths = [str(p) for p in (payload.get("workspacePaths") or [])]
        conv_id = str(payload.get("conversationId") or "").strip()
        goal_file = find_goal_file(cwd, ws_paths, conv_id)
        if goal_file is None:
            sys.stdout.write(json.dumps({"decision": "stop"}) + "\n")
            return 0

        reason = evaluate_goal(goal_file, conv_id)
        if reason:
            log_event("continue", reason)
            sys.stdout.write(json.dumps({"decision": "continue", "reason": reason}, ensure_ascii=False) + "\n")
        else:
            sys.stdout.write(json.dumps({"decision": "stop"}) + "\n")
        sys.stdout.flush()
        return 0
    except Exception as exc:
        log_event("error_stop", str(exc))
        sys.stdout.write(json.dumps({"decision": "stop"}) + "\n")
        sys.stdout.flush()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
