#!/usr/bin/env python3
"""Master Orchestrator Session Relay & Three-Tier Memory Handoff Engine (Auto Research v3.8).

Capabilities:
- Context-Health Watchdog (`status`): monitors active Antigravity conversation transcript volume & step count.
- Deterministic Handoff Capsule (`prepare`): builds `<project>/HANDOFF_CURRENT.md` (<6k tokens) + archived
  `runs/handoffs/gen_NNN_to_MMM.{md,json}` combining live cross-node GPU jobs, node2 GPU Broker allocations,
  in-flight/recent Codex Astra jobs & resumable threads, Git/worktree/eval-lock integrity, SOTA baselines,
  dead-end negative-result firewall, standing directives, and tactical relay memo.
- Four-State Atomic Generation Lease (`prepare` -> `claim` / `takeover` / `abort`) in `RESEARCH_GOAL.json`
  under `fcntl.flock`, coupled with `stop_goal_gate.py` & `pre_tool_guard.py` split-brain protection.
- Mode B Unattended API Relay (`auto-relay`): invokes Antigravity's local `ConversationService` Connect RPC
  (`CreateConversation` + `UpdateConversation`) to spawn and bind Generation-(N+1) automatically.
- Tier-3 Ancestor Transcript Forensics (`search-history`): searches verbatim `transcript.jsonl` logs across
  all retired generations without loading multi-hundred-MB histories into active context.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

HUB_ROOT = Path(os.environ.get("AUTO_RESEARCH_HOME") or Path(__file__).resolve().parents[1]).resolve()
sys.path.insert(0, str(HUB_ROOT / "scripts"))
sys.path.insert(0, str(HUB_ROOT / "mcp"))

from ar_config import USER_HOME, load_cluster_config  # noqa: E402
from log_experiment import parse_ledger  # noqa: E402
from research_state import (  # noqa: E402
    GOAL,
    LEDGER,
    LOCK,
    VERSION,
    atomic,
    digest,
    exclusive,
    fingerprint,
    now,
    private_root,
    read,
    save,
    state_dir,
    version,
)

PACKET_FILENAME = "HANDOFF_CURRENT.md"
MAX_PACKET_CHARS = 23500  # Strictly < ~6,000 tokens (~3% of working window)
DEFAULT_YELLOW_MB = 60.0
DEFAULT_RED_MB = 110.0
DEFAULT_YELLOW_STEPS = 220
DEFAULT_RED_STEPS = 360
DEFAULT_EXPIRES_SEC = 7200

_SECRET_PAT = re.compile(
    r"(?i)(Bearer\s+\S+|sk-[A-Za-z0-9_-]{14,}|AIza[\w-]{25,}|(?:password|passwd|api[_-]?key|access[_-]?token|csrf[_-]?token)\s*[:=]\s*\S+)"
)


def scrub_text(text: Any, limit: int = 0) -> str:
    s = _SECRET_PAT.sub("[REDACTED]", str(text if text is not None else "")).strip()
    if limit > 0 and len(s) > limit:
        return s[: max(0, limit - 3)] + "..."
    return s


def app_data_dir() -> Path:
    env_dir = os.environ.get("ANTIGRAVITY_APP_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve(strict=False)
    return (USER_HOME / ".gemini" / "antigravity-cli").resolve(strict=False)


def transcript_paths(conversation_id: str) -> tuple[Path, Path]:
    logs_dir = app_data_dir() / "brain" / conversation_id / ".system_generated" / "logs"
    return logs_dir / "transcript.jsonl", logs_dir / "transcript_full.jsonl"


def handoff_thresholds(goal: dict[str, Any]) -> dict[str, Any]:
    policy = goal.get("handoff_policy") if isinstance(goal.get("handoff_policy"), dict) else {}
    auto_mb_raw = goal.get("auto_handoff_mb", policy.get("auto_handoff_mb"))
    auto_mb: float | None = None
    if type(auto_mb_raw) in (int, float) and auto_mb_raw > 0:
        auto_mb = float(auto_mb_raw)
    red_mb = float(policy.get("red_mb") or auto_mb or DEFAULT_RED_MB)
    yellow_mb = float(policy.get("yellow_mb") or min(DEFAULT_YELLOW_MB, red_mb * 0.6))
    yellow_steps = int(policy.get("yellow_steps") or DEFAULT_YELLOW_STEPS)
    red_steps = int(policy.get("red_steps") or DEFAULT_RED_STEPS)
    auto_relay = bool(policy.get("auto_relay") or (auto_mb is not None))
    return {
        "yellow_mb": round(yellow_mb, 2),
        "red_mb": round(red_mb, 2),
        "yellow_steps": yellow_steps,
        "red_steps": red_steps,
        "auto_relay": auto_relay,
    }


def check_context_health(conversation_id: str, goal: dict[str, Any] | None = None) -> dict[str, Any]:
    cid = (conversation_id or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
    cfg = handoff_thresholds(goal or {})
    if not cid:
        return {
            "conversation_id": "",
            "available": False,
            "total_bytes": 0,
            "total_mb": 0.0,
            "step_count": 0,
            "zone": "green",
            **cfg,
        }
    compact, full = transcript_paths(cid)
    b_compact = compact.stat().st_size if compact.is_file() else 0
    b_full = full.stat().st_size if full.is_file() else 0
    # Also include step outputs directory if large, capped safely by quick top-level stat
    brain_dir = app_data_dir() / "brain" / cid
    total_bytes = b_compact + b_full
    step_count = 0
    if compact.is_file():
        try:
            with compact.open("rb") as fh:
                if b_compact > 16384:
                    fh.seek(b_compact - 16384)
                tail = fh.read().decode("utf-8", errors="ignore")
            idxs = [int(m.group(1)) for m in re.finditer(r'"step(?:Index|_index)"\s*:\s*(\d+)', tail)]
            if idxs:
                step_count = max(idxs)
            elif b_compact <= 8 * 1024 * 1024:
                with compact.open("rb") as fh2:
                    step_count = sum(1 for _ in fh2)
        except OSError:
            step_count = 0
    steps_dir = brain_dir / ".system_generated" / "steps"
    if step_count == 0 and steps_dir.is_dir():
        try:
            with os.scandir(steps_dir) as it:
                step_count = sum(1 for _ in it)
        except OSError:
            pass
    total_mb = round(total_bytes / (1024 * 1024), 2)
    if total_mb >= cfg["red_mb"] or step_count >= cfg["red_steps"]:
        zone = "red"
    elif total_mb >= cfg["yellow_mb"] or step_count >= cfg["yellow_steps"]:
        zone = "yellow"
    else:
        zone = "green"
    return {
        "conversation_id": cid,
        "available": compact.is_file() or full.is_file(),
        "compact_jsonl": str(compact),
        "compact_bytes": b_compact,
        "full_bytes": b_full,
        "total_bytes": total_bytes,
        "total_mb": total_mb,
        "step_count": step_count,
        "zone": zone,
        **cfg,
    }


def ensure_handoff_git_excluded(project: Path) -> None:
    exclude = project / ".git" / "info" / "exclude"
    if not exclude.parent.is_dir():
        return
    try:
        existing = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
        lines = {ln.strip() for ln in existing.splitlines()}
        additions = [x for x in (PACKET_FILENAME, "runs/") if x not in lines]
        if additions:
            prefix = existing.rstrip("\n") + ("\n" if existing.strip() else "")
            exclude.write_text(prefix + "\n".join(additions) + "\n", encoding="utf-8")
    except OSError:
        pass


def collect_git_and_lock_state(project: Path) -> dict[str, Any]:
    git_info: dict[str, Any] = {
        "is_git": False,
        "branch": "",
        "head_sha": "no-git",
        "dirty_files": [],
        "extra_worktrees": [],
        "eval_lock": {"present": False, "active": False, "verified": True, "issues": []},
    }
    try:
        r_head = subprocess.run(
            ["git", "-C", str(project), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if r_head.returncode == 0:
            git_info["is_git"] = True
            git_info["head_sha"] = r_head.stdout.strip()
            r_br = subprocess.run(
                ["git", "-C", str(project), "branch", "--show-current"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            git_info["branch"] = r_br.stdout.strip() or "DETACHED"
            r_st = subprocess.run(
                ["git", "-C", str(project), "status", "--porcelain"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if r_st.returncode == 0:
                git_info["dirty_files"] = [
                    ln.strip()
                    for ln in r_st.stdout.splitlines()
                    if ln.strip() and not ln.strip().endswith(PACKET_FILENAME)
                ][:25]
            r_wt = subprocess.run(
                ["git", "-C", str(project), "worktree", "list", "--porcelain"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if r_wt.returncode == 0:
                for ln in r_wt.stdout.splitlines():
                    if ln.startswith("worktree "):
                        wt_path = Path(ln.split(" ", 1)[1].strip()).resolve(strict=False)
                        if wt_path != project.resolve(strict=False):
                            git_info["extra_worktrees"].append(str(wt_path))
    except Exception:
        pass

    lock_path = project / LOCK
    if lock_path.is_file():
        git_info["eval_lock"]["present"] = True
        lock_data = read(lock_path, {})
        git_info["eval_lock"]["active"] = bool(lock_data.get("active"))
        git_info["eval_lock"]["locked_count"] = len(lock_data.get("locked_files") or {})
        try:
            from lock_eval_protocol import verify_lock_data

            ok, lock_issues = verify_lock_data(project, lock_data)
            git_info["eval_lock"]["verified"] = bool(ok)
            git_info["eval_lock"]["issues"] = lock_issues[:10]
        except Exception as exc:
            git_info["eval_lock"]["verified"] = False
            git_info["eval_lock"]["issues"] = [str(exc)]
    return git_info


def collect_compute_and_broker_state(project: Path) -> dict[str, Any]:
    from job_runtime import identity as jr_identity

    cfg, _ = load_cluster_config()
    reserve_cfg = cfg.get("gpu_auto_reserve") or {}
    status_path_str = str(reserve_cfg.get("status_file") or "").strip()
    broker_summary: dict[str, Any] = {"configured": bool(status_path_str)}
    if status_path_str and Path(status_path_str).is_file():
        snap = read(Path(status_path_str), {})
        brk = snap.get("broker") or {}
        broker_summary.update(
            host=reserve_cfg.get("host") or socket.gethostname(),
            allocated_auto_research=(brk.get("allocations") or {}).get("auto_research", []),
            target_quota_auto_research=(brk.get("target_quotas") or {}).get("auto_research"),
            yield_requests=brk.get("yield_requests") or {},
            reserved_standby=snap.get("reserved_by_us") or [],
        )

    cluster_root = Path.home() / ".local" / "state" / "auto-research" / "cluster"
    local_host = socket.gethostname()
    running_jobs: list[dict[str, Any]] = []
    recent_jobs: list[dict[str, Any]] = []
    proj_str = str(project.resolve())
    if cluster_root.is_dir():
        for node_dir in sorted(cluster_root.iterdir()):
            if not node_dir.is_dir():
                continue
            for jf in sorted(node_dir.glob("*.json")):
                row = read(jf, {})
                if not isinstance(row, dict):
                    continue
                if proj_str not in (str(row.get("target") or ""), str(row.get("project") or ""), str(row.get("workdir") or "")):
                    if not str(row.get("workdir") or "").startswith(proj_str + "/"):
                        continue
                state = str(row.get("state") or "UNKNOWN")
                if state == "RUNNING" and node_dir.name == local_host:
                    sup = row.get("supervisor")
                    if not sup or jr_identity(sup[0]) != sup:
                        state = "LOST"
                    elif time.time() - float(row.get("heartbeat") or 0) > 45:
                        state = "UNCONFIRMED"
                entry = {
                    "node": row.get("node") or node_dir.name,
                    "job_id": row.get("job_id"),
                    "pid": row.get("pid"),
                    "gpus": row.get("gpus"),
                    "state": state,
                    "log": row.get("log"),
                    "pid_file": row.get("pid_file"),
                    "started": row.get("started"),
                    "finished": row.get("finished"),
                }
                if state in ("RUNNING", "UNCONFIRMED"):
                    running_jobs.append(entry)
                else:
                    recent_jobs.append(entry)
    recent_jobs.sort(key=lambda x: float(x.get("finished") or x.get("started") or 0), reverse=True)
    return {
        "broker": broker_summary,
        "running_gpu_jobs": running_jobs,
        "recent_gpu_jobs": recent_jobs[:5],
    }


def collect_astra_state(project: Path) -> dict[str, Any]:
    import astra_runtime as rt

    proj_str = str(project.resolve())
    jobs_dir = private_root() / "jobs"
    in_flight: list[dict[str, Any]] = []
    recent: list[dict[str, Any]] = []
    if jobs_dir.is_dir():
        for st_file in jobs_dir.glob("*/state.json"):
            try:
                row = rt.observed(st_file.parent)
            except Exception:
                continue
            if row.get("project") != proj_str and row.get("cwd") != proj_str:
                continue
            item = {
                "job_id": row.get("job_id") or st_file.parent.name,
                "tool": row.get("tool"),
                "role": row.get("research_role") or row.get("preflight") or "interactive",
                "state": row.get("state"),
                "thread_id": row.get("thread_id"),
                "review_id": row.get("review_id"),
                "created_epoch": float(row.get("created_epoch") or 0),
                "created": row.get("created"),
            }
            if item["state"] in ("QUEUED", "RUNNING"):
                in_flight.append(item)
            else:
                recent.append(item)
    in_flight.sort(key=lambda x: x["created_epoch"], reverse=True)
    recent.sort(key=lambda x: x["created_epoch"], reverse=True)

    collab_tail: dict[str, Any] = {}
    collab = read(state_dir(project) / "collaboration.json", [])
    if isinstance(collab, list) and collab:
        last = collab[-1]
        collab_tail = {
            "job_id": last.get("job_id"),
            "decision": last.get("decision"),
            "reason": scrub_text(last.get("reason", ""), 320),
            "at": last.get("at") or last.get("created"),
            "turn": last.get("turn"),
        }
    return {
        "in_flight": in_flight,
        "recent": recent[:4],
        "latest_cycle": collab_tail,
    }


def collect_ledger_and_scheduler_state(project: Path) -> dict[str, Any]:
    _, rows = parse_ledger(project / LEDGER)
    by_decision = dict(collections.Counter(r.get("decision", "-") for r in rows))
    by_tier = dict(collections.Counter(r.get("tier", "-") for r in rows))

    def brief(r: dict[str, str]) -> dict[str, str]:
        return {
            "exp_id": r.get("exp_id", "-"),
            "tier": r.get("tier", "-"),
            "parent_id": r.get("parent_id", "-"),
            "primary_metric": scrub_text(r.get("primary_metric", "-"), 140),
            "decision": r.get("decision", "-"),
            "hypothesis": scrub_text(r.get("hypothesis", "-"), 160),
            "notes": scrub_text(r.get("notes", "-"), 180),
        }

    baselines = [
        brief(r)
        for r in rows
        if r.get("decision") == "baseline" or r.get("tier") in ("baseline_full", "baseline_sub")
    ][-4:]
    winners = [brief(r) for r in rows if r.get("decision") in ("keep", "good")][-8:]
    recent = [brief(r) for r in rows[-10:]]
    dead_ends = [
        brief(r)
        for r in rows
        if r.get("decision") in ("discard", "bad", "pruned_in_ablation")
    ][-10:]

    sched: dict[str, Any] = {"action": "inspect"}
    if (project / "HYPOTHESIS_TREE.json").is_file():
        try:
            import hypothesis_ctl as h

            view = h.control(project, "next-wave")
            sched = {
                "action": view.get("action"),
                "budget": view.get("budget"),
                "winners": view.get("winners"),
                "pending_ids": [c.get("id") for c in (view.get("pending") or [])],
            }
        except Exception as exc:
            sched = {"action": "error", "error": str(exc)}

    return {
        "total_rows": len(rows),
        "last_exp_id": rows[-1].get("exp_id") if rows else None,
        "by_decision": by_decision,
        "by_tier": by_tier,
        "baselines": baselines,
        "winners": winners,
        "recent": recent,
        "dead_ends": dead_ends,
        "scheduler": sched,
    }


def collect_document_map(project: Path, goal: dict[str, Any]) -> list[dict[str, Any]]:
    names = ["RESEARCH_PLAN.md", "CANONICAL_STORYLINE.md", "BLOCKERS.md"]
    for key in ("evidence_files", "required_files"):
        for item in goal.get(key) or []:
            if item not in names and item != LEDGER:
                names.append(item)
    docs: list[dict[str, Any]] = []
    for rel in names[:18]:
        fp = (project / rel).resolve(strict=False)
        docs.append(
            {
                "path": rel,
                "exists": fp.is_file(),
                "bytes": fp.stat().st_size if fp.is_file() else 0,
            }
        )
    return docs


def render_handoff_markdown(capsule: dict[str, Any], token: str) -> str:
    proj = capsule["project"]
    gen_from = capsule["from_generation"]
    gen_to = capsule["target_generation"]
    from_cid = capsule["from_conversation_id"] or "unclaimed"
    from_transcript, _ = transcript_paths(from_cid) if capsule["from_conversation_id"] else (Path("-"), Path("-"))

    lines: list[str] = [
        f"# Auto Research Master Handoff Capsule — `{ capsule['project_name'] }` (Gen-{gen_from} → Gen-{gen_to})",
        "",
        f"- **Project Dir**: `{proj}`",
        f"- **Release / Goal Version**: `v{VERSION}` / `goal_version={capsule['goal_version']}` (`revision={capsule['goal_revision'][:16]}`)",
        f"- **Lease Transfer**: `Gen-{gen_from}` (`{from_cid}`) → `Gen-{gen_to}` (claim token: `{token}`)",
        f"- **Prepared At**: `{capsule['created_at']}`",
        f"- **First Action Required**: `python3 {HUB_ROOT}/scripts/session_handoff.py claim --project-dir {shlex.quote(proj)} --token {token}`",
        "",
        "## 1. Standing Directives & Objective (Cross-Generation Invariants)",
        "",
        f"**Objective**: {scrub_text(capsule['objective'], 1800)}",
        "",
        f"**Current Phase**: `{scrub_text(capsule.get('current_phase') or 'active', 400)}`",
    ]
    if capsule.get("approved_queue"):
        lines.append(f"\n**Approved Queue**: {scrub_text(capsule['approved_queue'], 1400)}")

    directives = capsule.get("standing_directives") or []
    lines.append("\n**Standing Operator Directives (Preserve Across All Generations)**:")
    if directives:
        for d in directives:
            lines.append(f"- {scrub_text(d, 400)}")
    else:
        lines.append("- Use `gpt-6.3-astra` at full `ultra` / `persistent` reasoning depth with autonomous verification & evidence checks.")
        lines.append("- Respect `EVAL_PROTOCOL.lock.json`, frozen data paths, and `node2` GPU Broker consumer quotas (`auto_research`).")

    # Section 2: Tactical Memo
    memo = capsule.get("tactical_memo") or ""
    next_actions = capsule.get("next_actions") or []
    lines.extend(["", "## 2. Tactical Handoff Memo & Immediate Next Actions", ""])
    if memo:
        lines.append(scrub_text(memo, 3200))
    else:
        lines.append("_(Auto-generated checkpoint handoff; follow scheduler state, approved queue, and in-flight jobs below.)_")
    if next_actions:
        lines.append("\n**Immediate Next Actions**:")
        for idx, act in enumerate(next_actions, 1):
            lines.append(f"{idx}. {scrub_text(act, 450)}")

    # Section 3: Live Compute & GPU Broker
    comp = capsule["compute"]
    brk = comp["broker"]
    lines.extend(["", "## 3. Live GPU Jobs & Broker Ownership (Zero-Interruption Continuity)", ""])
    if brk.get("allocated_auto_research") is not None:
        lines.append(
            f"- **GPU Broker (`{brk.get('host')}`)**: `allocations.auto_research = {brk.get('allocated_auto_research')}` "
            f"(target quota: `{brk.get('target_quota_auto_research')}`, yield_requests: `{brk.get('yield_requests')}`, standby: `{brk.get('reserved_standby')}`)"
        )
    run_gpus = comp["running_gpu_jobs"]
    if run_gpus:
        lines.append("- **ACTIVE / IN-FLIGHT GPU JOBS (Check before launching new compute!)**:")
        for j in run_gpus:
            lines.append(
                f"  - `[{j['state']}]` node=`{j['node']}` gpus=`{j['gpus']}` pid=`{j['pid']}` job_id=`{j['job_id']}` log=`{j['log']}` "
                f"→ verify via `python3 {HUB_ROOT}/scripts/cluster_ctl.py check-job --node {j['node']} --pid {j['pid']} --job-id {j['job_id']} --log {shlex.quote(str(j['log'] or ''))}`"
            )
    else:
        lines.append("- **Active GPU Jobs**: None currently registered as `RUNNING`.")
    if comp["recent_gpu_jobs"]:
        rec_summary = ", ".join(
            f"{j['node']}:pid={j['pid']}({j['state']})" for j in comp["recent_gpu_jobs"][:3]
        )
        lines.append(f"- **Recent Completed GPU Jobs**: {rec_summary}")

    # Section 4: Astra Jobs & Threads
    ast = capsule["astra"]
    lines.extend(["", "## 4. In-Flight & Resumable Codex Astra State", ""])
    if ast["in_flight"]:
        lines.append("- **IN-FLIGHT ASTRA JOBS (Recover with `astra_wait`)**:")
        for j in ast["in_flight"]:
            lines.append(
                f"  - `{j['job_id']}` (`{j['tool']}` / role=`{j['role']}` / state=`{j['state']}`)"
            )
    else:
        lines.append("- **In-Flight Astra Jobs**: None.")
    if ast["recent"]:
        lines.append("- **Recent Completed Astra Jobs / Resumable Threads**:")
        for j in ast["recent"]:
            th = f", thread_id=`{j['thread_id']}`" if j.get("thread_id") else ""
            rv = f", review_id=`{j['review_id']}`" if j.get("review_id") else ""
            lines.append(f"  - `{j['job_id']}` (`{j['tool']}` / `{j['role']}` → `{j['state']}`{th}{rv})")
    if ast["latest_cycle"]:
        lc = ast["latest_cycle"]
        lines.append(
            f"- **Latest `astra_cycle` Record**: job=`{lc.get('job_id')}`, decision=`{lc.get('decision')}`, reason=`{lc.get('reason')}`"
        )

    # Section 5: Git & Eval Lock
    git_st = capsule["git"]
    el = git_st["eval_lock"]
    lines.extend(["", "## 5. Repository, Worktrees & Evaluation Lock Integrity", ""])
    lines.append(
        f"- **Git State**: branch=`{git_st['branch']}` HEAD=`{git_st['head_sha']}` | dirty_files=`{len(git_st['dirty_files'])}` | extra_worktrees=`{len(git_st['extra_worktrees'])}`"
    )
    if git_st["dirty_files"]:
        lines.append("  - Uncommitted files: `" + "`, `".join(git_st["dirty_files"][:10]) + "`")
    if git_st["extra_worktrees"]:
        lines.append("  - Unmerged/active worktrees: `" + "`, `".join(git_st["extra_worktrees"][:5]) + "`")
    lines.append(
        f"- **Eval Protocol Lock (`{LOCK}`)**: present=`{el['present']}`, active=`{el['active']}`, verified=`{el['verified']}`"
        + (f", issues=`{el['issues']}`" if el.get("issues") else "")
    )

    # Section 6: Scientific Ledger Funnel & Dead-End Firewall
    ldg = capsule["ledger"]
    sch = ldg["scheduler"]
    lines.extend(["", "## 6. Scientific Ledger Funnel & Dead-End Firewall", ""])
    lines.append(
        f"- **Ledger Summary**: `{ldg['total_rows']}` trials (last=`{ldg['last_exp_id']}`) | tiers=`{ldg['by_tier']}` | decisions=`{ldg['by_decision']}`"
    )
    lines.append(
        f"- **Scheduler (`hypothesis_ctl.py next-wave`)**: action=`{sch.get('action')}`, budget=`{sch.get('budget')}`, confirmed_winners=`{sch.get('winners')}`"
    )
    if ldg["baselines"]:
        lines.append("- **Anchor Baselines**:")
        for r in ldg["baselines"]:
            lines.append(f"  - `{r['exp_id']}` [`{r['tier']}`]: `{r['primary_metric']}` — {r['hypothesis']}")
    if ldg["winners"]:
        lines.append("- **Recent Positive / Kept Trials (`keep` / `good`)**:")
        for r in ldg["winners"][-5:]:
            lines.append(f"  - `{r['exp_id']}` [`{r['tier']}`, parent=`{r['parent_id']}`]: `{r['primary_metric']}` — {r['notes']}")
    if ldg["recent"]:
        lines.append("- **Latest Ledger Tail**:")
        for r in ldg["recent"][-6:]:
            lines.append(
                f"  - `{r['exp_id']}` (`{r['decision']}` / `{r['tier']}`): `{r['primary_metric']}` — {r['hypothesis']}"
            )
    if ldg["dead_ends"]:
        lines.append("- **DEAD-END / NEGATIVE-RESULT FIREWALL (Do NOT re-run these falsified ideas)**:")
        for r in ldg["dead_ends"][-8:]:
            lines.append(f"  - `{r['exp_id']}` (`{r['decision']}`): {r['hypothesis']} → {r['notes']}")

    # Section 7: L2 Document Map & L3 Ancestor Transcript Forensics
    lines.extend(["", "## 7. Knowledge Map (L2 Docs) & Lossless Ancestor Transcripts (L3)", ""])
    for d in capsule["documents"]:
        status_tag = f"{d['bytes']} bytes" if d["exists"] else "MISSING"
        lines.append(f"- `{d['path']}` ({status_tag})")
    lines.append(f"- **Direct Ancestor Verbatim Transcript (`Gen-{gen_from}`)**: `{from_transcript}`")
    lines.append(
        f"- **Forensic Search Across All Ancestor Sessions**: "
        f"`python3 {HUB_ROOT}/scripts/session_handoff.py search-history --project-dir {shlex.quote(proj)} --query \"<keywords>\"`"
    )

    text = "\n".join(lines) + "\n"
    if len(text) > MAX_PACKET_CHARS:
        text = text[: MAX_PACKET_CHARS - 120].rsplit("\n", 1)[0] + "\n\n_(Truncated to fit <6k-token hot-working-memory cap; see archived JSON for full lists.)_\n"
    return text


def build_bootstrap_prompt(project: Path, token: str, target_gen: int) -> str:
    p_str = str(project.resolve())
    return (
        f"[Auto Research Generation-{target_gen} Master Handoff]\n"
        f"You are taking over as the Generation-{target_gen} Master Orchestrator for project `{project.name}` at `{p_str}`.\n"
        f"Execute these exact onboarding steps in your first turn:\n"
        f"1. Claim the generation lease atomically:\n"
        f"   `python3 {HUB_ROOT}/scripts/session_handoff.py claim --project-dir {shlex.quote(p_str)} --token {token}`\n"
        f"2. Read `{p_str}/{PACKET_FILENAME}` in full and call `astra_cycle` (with `cwd=\"{p_str}\"`).\n"
        f"3. Reconcile any active GPU jobs (`cluster_ctl.py check-job`) or in-flight Astra jobs (`astra_wait`) listed in Section 3 & 4 without interrupting running compute.\n"
        f"4. Report a concise takeover confirmation and immediately proceed with the Immediate Next Actions / active research roadmap."
    )


def call_conversation_service(method: str, payload: dict[str, Any], timeout: float = 3.0) -> dict[str, Any] | None:
    """Invoke Antigravity's local Connect HTTP+JSON ConversationService bypassing any HTTP proxy."""
    if os.environ.get("AR_DISABLE_LS_RPC") == "1":
        return None
    ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not ls_addr or not csrf:
        return None
    url = f"http://{ls_addr}/product.v1.ConversationService/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
    except Exception:
        return None


def annotate_generations_best_effort(
    project_name: str, old_cid: str, old_gen: int, new_cid: str, new_gen: int
) -> dict[str, bool]:
    out = {"old_annotated": False, "new_annotated": False}
    if old_cid and old_cid != new_cid:
        r_old = call_conversation_service(
            "UpdateConversation",
            {
                "conversationId": old_cid,
                "annotations": {
                    "title": f"[Gen-{old_gen} Archived] {project_name}",
                    "tags": ["auto-research", project_name, f"gen-{old_gen}", "retired-handoff"],
                },
            },
        )
        out["old_annotated"] = r_old is not None
    if new_cid:
        r_new = call_conversation_service(
            "UpdateConversation",
            {
                "conversationId": new_cid,
                "annotations": {
                    "title": f"[Gen-{new_gen} Active] {project_name}",
                    "tags": ["auto-research", project_name, f"gen-{new_gen}", "active-owner"],
                },
            },
        )
        out["new_annotated"] = r_new is not None
    return out


def prepare_handoff(
    project: Path,
    *,
    memo: str = "",
    next_actions: list[str] | None = None,
    directives: list[str] | None = None,
    allow_dirty: bool = True,
    allow_reuse_pending: bool = False,
    expires_sec: int = DEFAULT_EXPIRES_SEC,
) -> dict[str, Any]:
    p = project.resolve()
    goal_file = p / GOAL
    if not goal_file.is_file():
        raise ValueError(f"Missing {GOAL} in {p}")
    root = state_dir(p)

    # Collect read-only runtime & scheduler snapshots outside .state.lock to avoid nested flock self-deadlock
    ensure_handoff_git_excluded(p)
    git_state = collect_git_and_lock_state(p)
    if not allow_dirty and git_state["dirty_files"]:
        raise ValueError(
            f"Project has uncommitted files ({git_state['dirty_files'][:5]}); commit a clean checkpoint or pass --allow-dirty."
        )
    compute_state = collect_compute_and_broker_state(p)
    astra_state = collect_astra_state(p)
    ledger_state = collect_ledger_and_scheduler_state(p)

    with exclusive(root / ".state.lock"):
        g = read(goal_file, {})
        if allow_reuse_pending and not memo and not next_actions and not directives:
            pending = g.get("pending_handoff")
            if (
                isinstance(pending, dict)
                and pending.get("token")
                and float(pending.get("expires_epoch") or 0) > time.time() + 60
                and (p / PACKET_FILENAME).is_file()
            ):
                target_gen = int(pending.get("target_generation") or (int(g.get("session_generation") or 1) + 1))
                return {
                    "ok": True,
                    "reused_pending": True,
                    "project": str(p),
                    "from_generation": pending.get("from_generation"),
                    "target_generation": target_gen,
                    "token": pending["token"],
                    "packet_path": str(p / PACKET_FILENAME),
                    "bootstrap_prompt": build_bootstrap_prompt(p, pending["token"], target_gen),
                }

        existing_dirs = list(g.get("standing_directives") or [])
        for d in directives or []:
            if d.strip() and d.strip() not in existing_dirs:
                existing_dirs.append(d.strip())
        if existing_dirs:
            g["standing_directives"] = existing_dirs

        cur_gen = int(g.get("session_generation") or 1)
        target_gen = cur_gen + 1 if g.get("conversation_id") else cur_gen
        from_cid = str(g.get("conversation_id") or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
        created_at = now()

        capsule = {
            "schema_version": "3.8",
            "project": str(p),
            "project_name": g.get("project") or p.name,
            "goal_version": g.get("goal_version", 1),
            "goal_revision": version(g),
            "from_generation": cur_gen,
            "target_generation": target_gen,
            "from_conversation_id": from_cid,
            "created_at": created_at,
            "objective": g.get("objective", ""),
            "current_phase": g.get("current_phase", ""),
            "approved_queue": g.get("approved_queue", ""),
            "standing_directives": existing_dirs,
            "tactical_memo": memo.strip(),
            "next_actions": [x.strip() for x in (next_actions or []) if x.strip()],
            "compute": compute_state,
            "astra": astra_state,
            "git": git_state,
            "ledger": ledger_state,
            "documents": collect_document_map(p, g),
            "handoff_history_count": len(g.get("handoff_history") or []),
        }

        seed_digest = digest([str(p), cur_gen, target_gen, from_cid, created_at, capsule["goal_revision"]])
        token = seed_digest[:24]
        md_text = render_handoff_markdown(capsule, token)

        handoff_dir = p / "runs" / "handoffs"
        handoff_dir.mkdir(parents=True, exist_ok=True)
        stem = f"gen_{cur_gen:03d}_to_{target_gen:03d}_{token[:8]}"
        arch_md = handoff_dir / f"{stem}.md"
        arch_json = handoff_dir / f"{stem}.json"

        atomic(p / PACKET_FILENAME, md_text)
        atomic(arch_md, md_text)
        save(arch_json, capsule)
        atomic(root / "HANDOFF.md", md_text)

        pkt_sha = fingerprint(p / PACKET_FILENAME)
        g["session_generation"] = cur_gen
        g["pending_handoff"] = {
            "token": token,
            "from_conversation_id": from_cid,
            "from_generation": cur_gen,
            "target_generation": target_gen,
            "packet_path": PACKET_FILENAME,
            "archive_md": f"runs/handoffs/{arch_md.name}",
            "archive_json": f"runs/handoffs/{arch_json.name}",
            "packet_sha256": pkt_sha,
            "last_exp_id": capsule["ledger"]["last_exp_id"],
            "ledger_rows": capsule["ledger"]["total_rows"],
            "created_at": created_at,
            "expires_epoch": round(time.time() + max(60, expires_sec), 2),
        }
        save(goal_file, g)

    return {
        "ok": True,
        "reused_pending": False,
        "project": str(p),
        "from_generation": cur_gen,
        "target_generation": target_gen,
        "from_conversation_id": from_cid,
        "token": token,
        "packet_path": str(p / PACKET_FILENAME),
        "packet_chars": len(md_text),
        "archive_md": str(arch_md),
        "archive_json": str(arch_json),
        "running_gpu_jobs": len(capsule["compute"]["running_gpu_jobs"]),
        "in_flight_astra_jobs": len(capsule["astra"]["in_flight"]),
        "bootstrap_prompt": build_bootstrap_prompt(p, token, target_gen),
    }


def claim_handoff(
    project: Path,
    *,
    token: str,
    conversation_id: str = "",
    allow_same_conversation: bool = False,
) -> dict[str, Any]:
    p = project.resolve()
    goal_file = p / GOAL
    if not goal_file.is_file():
        raise ValueError(f"Missing {GOAL} in {p}")
    new_cid = (conversation_id or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
    if not new_cid:
        raise ValueError("Missing new conversation_id (pass --conversation-id or run inside Antigravity session).")

    root = state_dir(p)
    old_cid = ""
    old_gen = 1
    target_gen = 1
    proj_name = p.name

    with exclusive(root / ".state.lock"):
        g = read(goal_file, {})
        proj_name = str(g.get("project") or p.name)
        pending = g.get("pending_handoff")

        # Idempotent re-claim if already claimed by this exact conversation
        if not pending and g.get("conversation_id") == new_cid:
            return {
                "ok": True,
                "idempotent": True,
                "project": str(p),
                "conversation_id": new_cid,
                "session_generation": int(g.get("session_generation") or 1),
            }

        if not isinstance(pending, dict) or pending.get("token") != token:
            raise ValueError("Invalid or already-consumed handoff token.")
        if float(pending.get("expires_epoch") or 0) < time.time():
            raise ValueError("Handoff token expired; run `session_handoff.py prepare` or `takeover` to issue a fresh ticket.")

        old_cid = str(pending.get("from_conversation_id") or g.get("conversation_id") or "").strip()
        if old_cid and old_cid == new_cid and not allow_same_conversation:
            raise ValueError(
                "Cannot claim handoff from the same retiring conversation_id; launch a fresh generation session first."
            )

        old_gen = int(pending.get("from_generation") or g.get("session_generation") or 1)
        target_gen = int(pending.get("target_generation") or (old_gen + 1))

        history = list(g.get("handoff_history") or [])
        if old_cid and old_cid != new_cid:
            t_compact, _ = transcript_paths(old_cid)
            history.append(
                {
                    "generation": old_gen,
                    "conversation_id": old_cid,
                    "successor_conversation_id": new_cid,
                    "retired_at": now(),
                    "ledger_rows_at_handoff": pending.get("ledger_rows"),
                    "last_exp_id": pending.get("last_exp_id"),
                    "packet_archive": pending.get("archive_md"),
                    "transcript_jsonl": str(t_compact),
                }
            )
        g["handoff_history"] = history
        g["conversation_id"] = new_cid
        g["session_generation"] = target_gen
        g.pop("pending_handoff", None)
        save(goal_file, g)

    annotations = annotate_generations_best_effort(proj_name, old_cid, old_gen, new_cid, target_gen)
    return {
        "ok": True,
        "idempotent": False,
        "project": str(p),
        "previous_conversation_id": old_cid,
        "conversation_id": new_cid,
        "session_generation": target_gen,
        "retired_generations_count": len(read(goal_file, {}).get("handoff_history") or []),
        **annotations,
    }


def takeover_handoff(
    project: Path,
    *,
    conversation_id: str = "",
    memo: str = "",
    next_actions: list[str] | None = None,
) -> dict[str, Any]:
    new_cid = (conversation_id or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
    if not new_cid:
        raise ValueError("Missing conversation_id for takeover.")
    prep = prepare_handoff(
        project,
        memo=memo or "Direct takeover recovery from disk ledger & active runtime state.",
        next_actions=next_actions,
        allow_dirty=True,
    )
    claimed = claim_handoff(
        project,
        token=prep["token"],
        conversation_id=new_cid,
        allow_same_conversation=True,
    )
    return {"ok": True, "prepared": prep, "claimed": claimed}


def abort_handoff(project: Path) -> dict[str, Any]:
    p = project.resolve()
    goal_file = p / GOAL
    if not goal_file.is_file():
        raise ValueError(f"Missing {GOAL} in {p}")
    with exclusive(state_dir(p) / ".state.lock"):
        g = read(goal_file, {})
        had = g.pop("pending_handoff", None)
        save(goal_file, g)
    return {
        "ok": True,
        "aborted": bool(had),
        "conversation_id": g.get("conversation_id"),
        "session_generation": int(g.get("session_generation") or 1),
    }


def detect_tmux_session(explicit: str = "") -> str:
    if explicit.strip():
        return explicit.strip()
    if not os.environ.get("TMUX"):
        return ""
    try:
        r = subprocess.run(
            ["tmux", "display-message", "-p", "#S"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if r.returncode == 0:
            return r.stdout.strip()
    except Exception:
        pass
    return ""


def rotate_tmux_handoff(
    project: Path,
    *,
    tmux_session: str = "",
    memo: str = "",
    next_actions: list[str] | None = None,
    directives: list[str] | None = None,
    model: str = "",
    effort: str = "",
    delay_sec: float = 3.0,
) -> dict[str, Any]:
    """In-session self-handoff: freeze capsule, annotate retiring gen, and schedule detached tmux respawn."""
    p = project.resolve()
    sess = detect_tmux_session(tmux_session)
    if not sess:
        raise ValueError("Missing --tmux-session (and not running inside a detectable tmux session).")
    chk = subprocess.run(["tmux", "has-session", "-t", sess], capture_output=True, text=True)
    if chk.returncode != 0:
        raise ValueError(f"tmux session '{sess}' does not exist.")

    prep = prepare_handoff(
        p,
        memo=memo,
        next_actions=next_actions,
        directives=directives,
        allow_dirty=True,
    )
    goal_file = p / GOAL
    with exclusive(state_dir(p) / ".state.lock"):
        g = read(goal_file, {})
        if isinstance(g.get("pending_handoff"), dict):
            g["pending_handoff"]["rotation_scheduled"] = True
            g["pending_handoff"]["tmux_session"] = sess
            save(goal_file, g)
        proj_name = str(g.get("project") or p.name)

    old_cid = str(prep.get("from_conversation_id") or "").strip()
    old_gen = int(prep.get("from_generation") or 1)
    old_annotated = False
    if old_cid:
        r_old = call_conversation_service(
            "UpdateConversation",
            {
                "conversationId": old_cid,
                "annotations": {
                    "title": f"[Gen-{old_gen} Archived] {proj_name}",
                    "tags": ["auto-research", proj_name, f"gen-{old_gen}", "retired-handoff"],
                },
            },
        )
        old_annotated = r_old is not None

    launcher = HUB_ROOT / "bin" / "agy-research"
    cmd = [str(launcher), "--handoff", "--no-attach", "-P", str(p), "-t", sess]
    if model.strip():
        cmd.extend(["--model", model.strip()])
    if effort.strip():
        cmd.extend(["--effort", effort.strip()])
    delay = max(0.5, min(30.0, float(delay_sec)))
    helper_py = (
        f"import os, time; time.sleep({delay!r}); os.execv({cmd[0]!r}, {cmd!r})"
    )
    subprocess.Popen(
        [sys.executable, "-c", helper_py],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        cwd=str(p),
    )
    return {
        "ok": True,
        "mode": "rotate-tmux",
        "tmux_session": sess,
        "handoff_in_sec": delay,
        "old_annotated": old_annotated,
        "prepared": prep,
        "message": (
            f"Generation {prep['target_generation']} handoff scheduled for tmux session '{sess}' in {delay}s. "
            "End your turn now; the tmux pane will switch to the fresh conversation automatically."
        ),
    }


def auto_relay_handoff(
    project: Path,
    *,
    memo: str = "",
    next_actions: list[str] | None = None,
    model: str = "pro",
    tmux_session: str = "",
) -> dict[str, Any]:
    """Mode B: Spawn Generation-(N+1) via Antigravity ConversationService and atomically transfer the lease."""
    p = project.resolve()
    prep = prepare_handoff(project=p, memo=memo, next_actions=next_actions, allow_dirty=True)
    g = read(p / GOAL, {})
    proj_name = str(g.get("project") or p.name)
    target_gen = prep["target_generation"]

    req_body: dict[str, Any] = {
        "title": f"[Gen-{target_gen} Active] {proj_name}",
        "model": model,
        "tags": ["auto-research", proj_name, f"gen-{target_gen}", "active-owner"],
        "prompt": [{"text": prep["bootstrap_prompt"]}],
    }
    proj_id = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
    if proj_id:
        req_body["projectId"] = proj_id

    resp = call_conversation_service("CreateConversation", req_body, timeout=15.0)
    new_cid = str(((resp or {}).get("conversation") or {}).get("id") or "").strip()
    if not new_cid:
        raise RuntimeError(
            "ConversationService/CreateConversation unavailable or did not return conversation.id; "
            "pending handoff ticket preserved cleanly so operator can run `agy-research --handoff`."
        )

    claimed = claim_handoff(p, token=prep["token"], conversation_id=new_cid)
    tmux_switched = False
    sess = detect_tmux_session(tmux_session) if tmux_session else ""
    if sess:
        launcher = HUB_ROOT / "bin" / "agy-research"
        respawn_cmd = [
            "tmux",
            "respawn-pane",
            "-k",
            "-t",
            sess,
            "-c",
            str(p),
            str(launcher),
            "-P",
            str(p),
            "--",
            "-r",
            new_cid,
        ]
        helper_py = f"import subprocess, time; time.sleep(2.0); subprocess.run({respawn_cmd!r})"
        subprocess.Popen(
            [sys.executable, "-c", helper_py],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            cwd=str(p),
        )
        tmux_switched = True

    return {
        "ok": True,
        "mode": "auto-relay",
        "new_conversation_id": new_cid,
        "session_generation": target_gen,
        "tmux_switched": tmux_switched,
        "prepared": prep,
        "claimed": claimed,
    }


def search_ancestor_history(
    project: Path,
    *,
    query: str,
    limit: int = 15,
    generation: int | None = None,
) -> dict[str, Any]:
    p = project.resolve()
    g = read(p / GOAL, {})
    terms = [t.lower() for t in query.split() if t.strip()]
    if not terms:
        raise ValueError("Non-empty --query required.")

    targets: list[tuple[int, str, Path]] = []
    for item in g.get("handoff_history") or []:
        if not isinstance(item, dict) or not item.get("conversation_id"):
            continue
        gen_num = int(item.get("generation") or 0)
        if generation is not None and gen_num != generation:
            continue
        cid = str(item["conversation_id"])
        tp = Path(item.get("transcript_jsonl") or transcript_paths(cid)[0])
        targets.append((gen_num, cid, tp))

    cur_cid = str(g.get("conversation_id") or "").strip()
    cur_gen = int(g.get("session_generation") or 1)
    if cur_cid and (generation is None or generation == cur_gen):
        targets.append((cur_gen, cur_cid, transcript_paths(cur_cid)[0]))

    hits: list[dict[str, Any]] = []
    scanned_files = 0
    for gen_num, cid, tp in reversed(targets):
        if not tp.is_file():
            continue
        scanned_files += 1
        try:
            with tp.open("r", encoding="utf-8", errors="replace") as fh:
                for line_no, raw in enumerate(fh, 1):
                    low = raw.lower()
                    if not all(t in low for t in terms):
                        continue
                    snippet = scrub_text(raw, 420)
                    has_trunc = '"truncated_fields"' in raw
                    hits.append(
                        {
                            "generation": gen_num,
                            "conversation_id": cid,
                            "line": line_no,
                            "has_truncated_fields": has_trunc,
                            "transcript_jsonl": str(tp),
                            "snippet": snippet,
                        }
                    )
                    if len(hits) >= max(1, min(50, limit)):
                        break
        except OSError:
            continue
        if len(hits) >= max(1, min(50, limit)):
            break

    return {
        "project": str(p),
        "query": query,
        "scanned_transcripts": scanned_files,
        "total_hits_returned": len(hits),
        "hits": hits,
    }


def status_report(project: Path, conversation_id: str = "") -> dict[str, Any]:
    p = project.resolve()
    g = read(p / GOAL, {})
    if not g:
        raise ValueError(f"Missing or empty {GOAL} in {p}")
    cid = (conversation_id or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or str(g.get("conversation_id") or "")).strip()
    health = check_context_health(cid, g)
    git_st = collect_git_and_lock_state(p)
    comp = collect_compute_and_broker_state(p)
    ast = collect_astra_state(p)
    retired = [
        {"generation": h.get("generation"), "conversation_id": h.get("conversation_id"), "retired_at": h.get("retired_at")}
        for h in (g.get("handoff_history") or [])
        if isinstance(h, dict)
    ]
    return {
        "release": VERSION,
        "project": str(p),
        "project_name": g.get("project") or p.name,
        "active_owner_conversation_id": g.get("conversation_id") or "",
        "session_generation": int(g.get("session_generation") or 1),
        "pending_handoff": g.get("pending_handoff"),
        "retired_generations": retired,
        "standing_directives": g.get("standing_directives") or [],
        "context_health": health,
        "checkpoint_readiness": {
            "git_clean": len(git_st["dirty_files"]) == 0,
            "dirty_files": git_st["dirty_files"],
            "extra_worktrees": git_st["extra_worktrees"],
            "eval_lock_verified": git_st["eval_lock"]["verified"],
            "running_gpu_jobs": len(comp["running_gpu_jobs"]),
            "in_flight_astra_jobs": len(ast["in_flight"]),
            "packet_exists": (p / PACKET_FILENAME).is_file(),
        },
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Master Orchestrator Session Relay & Context Rotation Controller")
    sub = p.add_subparsers(dest="subcmd", required=True)

    s_st = sub.add_parser("status", help="Inspect generation lease, context health zone, and checkpoint readiness")
    s_st.add_argument("--project-dir", type=Path, default=Path.cwd())
    s_st.add_argument("--conversation-id", default="")

    s_pr = sub.add_parser("prepare", help="Freeze HANDOFF_CURRENT.md capsule and mint a pending handoff ticket")
    s_pr.add_argument("--project-dir", type=Path, required=True)
    s_pr.add_argument("--memo", default="", help="Tactical relay memo from retiring generation")
    s_pr.add_argument("--memo-file", type=Path, help="Optional file containing tactical relay memo")
    s_pr.add_argument("--next-action", action="append", default=[], help="Ordered immediate next action (repeatable)")
    s_pr.add_argument("--directive", action="append", default=[], help="Add a permanent standing directive (repeatable)")
    s_pr.add_argument("--require-clean-git", action="store_true", help="Fail if git status has uncommitted files")
    s_pr.add_argument("--allow-reuse-pending", action="store_true", help="Reuse unexpired pending ticket if already prepared")
    s_pr.add_argument("--expires-sec", type=int, default=DEFAULT_EXPIRES_SEC)

    s_cl = sub.add_parser("claim", help="Atomically claim generation-(N+1) ownership and retire generation-N")
    s_cl.add_argument("--project-dir", type=Path, required=True)
    s_cl.add_argument("--token", required=True)
    s_cl.add_argument("--conversation-id", default="")
    s_cl.add_argument("--allow-same-conversation", action="store_true")

    s_tk = sub.add_parser("takeover", help="One-step recovery takeover when previous master conversation exited/crashed")
    s_tk.add_argument("--project-dir", type=Path, required=True)
    s_tk.add_argument("--conversation-id", default="")
    s_tk.add_argument("--memo", default="")
    s_tk.add_argument("--next-action", action="append", default=[])

    s_ab = sub.add_parser("abort", help="Cancel an unclaimed pending_handoff ticket cleanly")
    s_ab.add_argument("--project-dir", type=Path, required=True)

    s_bp = sub.add_parser("bootstrap-prompt", help="Print raw bootstrap prompt for an active pending_handoff ticket")
    s_bp.add_argument("--project-dir", type=Path, required=True)

    s_rt = sub.add_parser("rotate-tmux", help="In-session self-handoff: freeze capsule and respawn tmux pane with fresh Generation-(N+1)")
    s_rt.add_argument("--project-dir", type=Path, required=True)
    s_rt.add_argument("--tmux-session", default="", help="Target tmux session name (auto-detected from $TMUX if omitted)")
    s_rt.add_argument("--memo", default="")
    s_rt.add_argument("--memo-file", type=Path)
    s_rt.add_argument("--next-action", action="append", default=[])
    s_rt.add_argument("--directive", action="append", default=[])
    s_rt.add_argument("--model", default="")
    s_rt.add_argument("--effort", default="")
    s_rt.add_argument("--delay-sec", type=float, default=3.0)

    s_ar = sub.add_parser("auto-relay", help="Spawn Generation-(N+1) via ConversationService and transfer lease automatically")
    s_ar.add_argument("--project-dir", type=Path, required=True)
    s_ar.add_argument("--memo", default="")
    s_ar.add_argument("--next-action", action="append", default=[])
    s_ar.add_argument("--model", default="pro")
    s_ar.add_argument("--tmux-session", default="")

    s_sh = sub.add_parser("search-history", help="Search verbatim transcript.jsonl logs across ancestor generations")
    s_sh.add_argument("--project-dir", type=Path, required=True)
    s_sh.add_argument("--query", required=True)
    s_sh.add_argument("--limit", type=int, default=15)
    s_sh.add_argument("--generation", type=int, default=None)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.subcmd == "status":
        out = status_report(args.project_dir, args.conversation_id)
    elif args.subcmd == "prepare":
        memo_text = args.memo
        if args.memo_file:
            memo_text = args.memo_file.read_text(encoding="utf-8")
        out = prepare_handoff(
            args.project_dir,
            memo=memo_text,
            next_actions=args.next_action,
            directives=args.directive,
            allow_dirty=not args.require_clean_git,
            allow_reuse_pending=args.allow_reuse_pending,
            expires_sec=args.expires_sec,
        )
    elif args.subcmd == "claim":
        out = claim_handoff(
            args.project_dir,
            token=args.token,
            conversation_id=args.conversation_id,
            allow_same_conversation=args.allow_same_conversation,
        )
    elif args.subcmd == "takeover":
        out = takeover_handoff(
            args.project_dir,
            conversation_id=args.conversation_id,
            memo=args.memo,
            next_actions=args.next_action,
        )
    elif args.subcmd == "abort":
        out = abort_handoff(args.project_dir)
    elif args.subcmd == "bootstrap-prompt":
        p = args.project_dir.resolve()
        g = read(p / GOAL, {})
        pending = g.get("pending_handoff")
        if not isinstance(pending, dict) or not pending.get("token"):
            raise ValueError("No pending_handoff ticket; run `prepare` first.")
        sys.stdout.write(
            build_bootstrap_prompt(p, pending["token"], int(pending.get("target_generation") or 2))
        )
        return 0
    elif args.subcmd == "rotate-tmux":
        memo_text = args.memo
        if args.memo_file:
            memo_text = args.memo_file.read_text(encoding="utf-8")
        out = rotate_tmux_handoff(
            args.project_dir,
            tmux_session=args.tmux_session,
            memo=memo_text,
            next_actions=args.next_action,
            directives=args.directive,
            model=args.model,
            effort=args.effort,
            delay_sec=args.delay_sec,
        )
    elif args.subcmd == "auto-relay":
        out = auto_relay_handoff(
            args.project_dir,
            memo=args.memo,
            next_actions=args.next_action,
            model=args.model,
            tmux_session=args.tmux_session,
        )
    elif args.subcmd == "search-history":
        out = search_ancestor_history(
            args.project_dir,
            query=args.query,
            limit=args.limit,
            generation=args.generation,
        )
    else:
        parser.error(f"Unknown subcmd: {args.subcmd}")
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
