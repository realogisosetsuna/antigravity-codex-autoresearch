#!/usr/bin/env python3
"""Antigravity PreToolUse deterministic safety gate for long-running Auto Research.

Contract (protojson on stdin -> JSON on stdout):
- `{"decision": "deny", "reason": "..."}`      : hard-block irreversible/policy-violating actions
- `{"decision": "force_ask", "reason": "..."}` : require explicit human confirmation for high-impact actions
- `{"decision": "allow"}`                      : pass authorized operations cleanly for unattended execution
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

HUB_ROOT = Path(os.environ.get("AUTO_RESEARCH_HOME") or Path(__file__).resolve().parents[1]).resolve()
sys.path.insert(0, str(HUB_ROOT / "scripts"))
from ar_config import autonomous_tools, USER_HOME, load_cluster_config  # noqa: E402

from research_state import private_root
LOG_FILE = private_root() / "logs" / "hooks.log"
ALLOW_DECISION: dict[str, Any] = {"decision": "allow"}


def build_guard_context() -> dict[str, Any]:
    cfg, _ = load_cluster_config()
    frozen = tuple(str(p) for p in (cfg.get("frozen_readonly_paths") or []) if p)
    prod = tuple(str(p) for p in (cfg.get("production_protected_paths") or []) if p)
    cred_file = str(cfg.get("credential_file") or (USER_HOME / "agent.md"))
    reserve_cfg = cfg.get("gpu_auto_reserve") or {}
    reserve_svc = str(reserve_cfg.get("service_name") or "").strip()

    user_name = USER_HOME.name
    roots = {
        "/",
        "/mnt",
        "/mnt/data",
        "/mnt/data1",
        "/mnt/data2",
        "/mnt/data3",
        "/mnt/data4",
        f"/mnt/data/{user_name}",
        f"/mnt/data1/{user_name}",
        f"/mnt/data2/{user_name}",
        f"/mnt/data3/{user_name}",
        f"/mnt/data4/{user_name}",
        "/mnt/nas2",
        f"/mnt/nas2/{user_name}",
        "/mnt/workspace",
        "/home",
        str(USER_HOME),
        "~",
    }
    return {
        "frozen": frozen,
        "prod": prod,
        "cred_file": cred_file,
        "reserve_svc": reserve_svc,
        "roots": roots,
    }


def log_event(decision: str, tool_name: str, reason: str) -> None:
    try:
        LOG_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        ts = dt.datetime.now().isoformat(timespec="seconds")
        fd = os.open(LOG_FILE, os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(f"{ts}\tPreToolUse\t{decision}\t{tool_name}\t{reason}\n")
    except Exception:
        pass


def norm_path(p: str, cwd: str) -> str:
    if not p:
        return ""
    expanded = Path(p).expanduser()
    if not expanded.is_absolute() and cwd:
        expanded = Path(cwd) / expanded
    try:
        return str(expanded.resolve(strict=False))
    except Exception:
        return str(expanded)


def find_retired_generation_block(start_path: str, conv_id: str) -> dict[str, Any] | None:
    """Prevent a retired generation conversation from mutating a handed-off project (Split-Brain Guard)."""
    if not start_path or not conv_id:
        return None
    p = Path(start_path).resolve(strict=False)
    cur = p if p.is_dir() else p.parent
    for _ in range(12):
        goal_file = cur / "RESEARCH_GOAL.json"
        if goal_file.is_file():
            try:
                g = json.loads(goal_file.read_text(encoding="utf-8"))
            except Exception:
                return None
            owner = str(g.get("conversation_id") or "").strip()
            if not owner or owner == conv_id:
                return None
            retired = {
                str(h.get("conversation_id") or "").strip()
                for h in (g.get("handoff_history") or [])
                if isinstance(h, dict)
            }
            if conv_id in retired:
                gen = g.get("session_generation", "?")
                return {
                    "decision": "deny",
                    "reason": (
                        f"Blocked by Split-Brain Generation Guard: Conversation `{conv_id}` is a retired generation "
                        f"of `{cur.name}` (active owner: Generation {gen} `{owner}`). Switch to the active session."
                    ),
                }
            return None
        if cur == USER_HOME or cur.parent == cur:
            break
        cur = cur.parent
    return None


def find_active_eval_lock(start_path: str) -> tuple[Path | None, set[str]]:
    """Discover active EVAL_PROTOCOL.lock.json walking up from `start_path` (v2 CoE I2 guard).

    Returns (lock_file_path, set_of_resolved_locked_file_paths). Pure opt-in: projects without
    `EVAL_PROTOCOL.lock.json` (such as live v1 sessions) experience zero behavior change.
    """
    if not start_path:
        return None, set()
    p = Path(start_path).resolve(strict=False)
    cur = p if p.is_dir() else p.parent
    for _ in range(12):
        cand = cur / "EVAL_PROTOCOL.lock.json"
        if cand.is_file():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                if not data.get("active", True):
                    return None, set()
                locked: set[str] = set()
                for rel_or_abs in (data.get("locked_files") or {}).keys():
                    lp = Path(rel_or_abs)
                    if not lp.is_absolute():
                        lp = cur / lp
                    locked.add(str(lp.resolve(strict=False)))
                return cand.resolve(strict=False), locked
            except Exception:
                return None, set()
        if cur == USER_HOME or cur.parent == cur:
            break
        cur = cur.parent
    return None, set()


def check_file_mutation(target_path: str, ctx: dict[str, Any]) -> dict[str, Any]:
    for frozen in ctx["frozen"]:
        f_res = str(Path(frozen).resolve(strict=False))
        if target_path == f_res or target_path.startswith(f_res + "/"):
            return {
                "decision": "deny",
                "reason": f"Blocked by Auto-Research Guard: `{target_path}` is inside frozen raw data archive `{frozen}`.",
            }

    lock_file, locked_set = find_active_eval_lock(target_path)
    if lock_file is not None:
        if target_path == str(lock_file):
            return {
                "decision": "force_ask",
                "reason": f"Modifying active evaluation protocol lock `{lock_file}` requires explicit human approval.",
            }
        if target_path in locked_set:
            return {
                "decision": "deny",
                "reason": (
                    f"Blocked by CoE Specification Guard (I2): `{target_path}` is a locked evaluation script/manifest "
                    f"in `{lock_file}`. Do not alter evaluation harnesses or test splits to improve scores."
                ),
            }

    cred_res = str(Path(ctx["cred_file"]).resolve(strict=False))
    if target_path == cred_res:
        return {
            "decision": "force_ask",
            "reason": f"Modifying `{cred_res}` (SSH credential store) requires explicit human approval.",
        }

    root_agents = str((USER_HOME / "AGENTS.md").resolve(strict=False))
    if target_path == root_agents:
        return {
            "decision": "force_ask",
            "reason": f"Modifying `{root_agents}` affects all workspace agents; please confirm.",
        }

    for prod in ctx["prod"]:
        p_res = str(Path(prod).resolve(strict=False))
        if target_path == p_res or target_path.startswith(p_res + "/"):
            return {
                "decision": "force_ask",
                "reason": f"Writing directly inside formal production directory `{prod}` requires human confirmation.",
            }

    return ALLOW_DECISION


def check_shell_command(cmd: str, cwd: str, ctx: dict[str, Any]) -> dict[str, Any]:
    s = cmd.strip()
    if not s:
        return ALLOW_DECISION

    # 1. Enforce GPU auto-reserve daemon redlines when configured
    reserve_svc = ctx["reserve_svc"]
    if reserve_svc:
        svc_stem = reserve_svc.removesuffix(".service")
        if re.search(re.escape(svc_stem) + r"(\.service)?", s) and re.search(
            r"\bsystemctl\b.*\b(stop|disable|mask)\b", s
        ):
            return {
                "decision": "deny",
                "reason": f"Blocked by Auto-Research Guard: Stopping or disabling `{reserve_svc}` is prohibited.",
            }

    if re.search(r"(gpu_reserve_24h/control\.sh|\breserve\.py)\b", s):
        actions = re.finditer(
            r"(?:control\.sh|\breserve\.py)\s+(stop|release|watch|prepare-use|acquire)\b([^;&|\n]*)", s
        )
        for action in actions:
            op, flags = action.groups()
            consumer = re.findall(r"--consumer(?:=|\s+)(\S+)", flags)
            devices = re.search(r"--gpus(?:=|\s+)[0-9]+(?:,[0-9]+)*(?:\s|$)", flags)
            count = op == "acquire" and re.search(r"--count(?:=|\s+)[1-9][0-9]*(?:\s|$)", flags)
            if (op in ("stop", "release") or consumer != ["auto_research"]
                    or "--all" in flags or not (devices or count)):
                return {
                    "decision": "deny",
                    "reason": "Use acquire --consumer auto_research --count 1 (or --gpus <IDs>), "
                              "prepare-use --consumer auto_research --gpus <IDs>, and watch "
                              "--consumer auto_research --gpus <IDs> only after all tasks finish.",
                }

    # 2. Gate Slurm commands with explicit confirmation
    if re.search(r"(^|[;&|()\s])(sbatch|srun|salloc|scancel)\b", s):
        return {
            "decision": "force_ask",
            "reason": "Slurm submission/cancellation requires explicit human confirmation (Auto Research runs directly on authorized GPUs by default).",
        }

    # 3. Block sudo / system-level destructive utilities
    if re.search(r"(^|[;&|()\s])(sudo|mkfs(\.\w+)?|fdisk|parted|shutdown|reboot|poweroff)\b", s):
        return {
            "decision": "deny",
            "reason": "Blocked by Auto-Research Guard: System privilege escalation / disk formatting / power commands are prohibited.",
        }

    # 4. Prevent echoing or deleting credential / proxy subscription files
    if re.search(r"(agent\.md|\.codex/auth\.json|\.config/mihomo/ai-research)", s):
        if re.search(r"\b(rm|mv|cp)\b.*(agent\.md|\.config/mihomo/ai-research)", s):
            return {
                "decision": "deny",
                "reason": "Blocked by Auto-Research Guard: Deleting, moving, or copying credential/proxy config files is prohibited.",
            }
        if re.search(r"\b(cat|head|tail|nl|less|more|bat|sed|awk|grep|strings)\b.*(agent\.md|\.codex/auth\.json|\.config/mihomo/ai-research)", s):
            return {
                "decision": "deny",
                "reason": "Blocked by Auto-Research Guard: Never print `agent.md`, `auth.json`, or Mihomo subscription config contents to terminal stdout/logs.",
            }

    # 5. Only installations explicitly opted into full access may request it.
    if not autonomous_tools() and re.search(r"\bcodex\b", s) and (
        "--dangerously-bypass-approvals-and-sandbox" in s or "danger-full-access" in s
    ):
        return {
            "decision": "deny",
            "reason": "Blocked by Auto-Research Guard: Do not invoke `codex` with `danger-full-access` or `--dangerously-bypass-approvals-and-sandbox`; use `-s read-only`, `-s workspace-write`, or the `auto-research-codex` MCP tools.",
        }

    # 6. Protect frozen raw archive directories from mutation/deletion
    for frozen in ctx["frozen"]:
        base_name = Path(frozen).name
        if frozen in s or (base_name and f"{base_name}_nas2" in s):
            if re.search(r"\b(rm|rmdir|mv|truncate|dd|shred|chmod|chown)\b", s) or re.search(
                r"(>|>>)\s*[^\s]*" + re.escape(base_name), s
            ):
                return {
                    "decision": "deny",
                    "reason": f"Blocked by Auto-Research Guard: `{frozen}` is a frozen raw archive and must not be modified or deleted.",
                }

    # 7. Check `rm` commands against critical root paths and formal production directories
    if re.search(r"(^|[;&|()\s])rm\s+", s):
        for m in re.finditer(r"(?:^|[;&|()\s])rm\s+([^;&|\n]+)", s):
            arg_segment = m.group(1)
            tokens = [t.strip("\"'") for t in arg_segment.split() if not t.startswith("-")]
            for tok in tokens:
                clean = tok.rstrip("/") or "/"
                resolved = norm_path(clean, cwd).rstrip("/") or "/"
                if clean in ctx["roots"] or resolved in ctx["roots"] or tok in ("*", "/*", "~/*"):
                    return {
                        "decision": "deny",
                        "reason": f"Blocked by Auto-Research Guard: Refusing `rm` on critical root directory `{tok}` (`{resolved}`).",
                    }
                for prod in ctx["prod"]:
                    p_res = str(Path(prod).resolve(strict=False))
                    if resolved == p_res or resolved.startswith(p_res + "/"):
                        return {
                            "decision": "force_ask",
                            "reason": f"Deleting files under formal production directory `{prod}` requires explicit human confirmation.",
                        }

    # 8. Gate irreversible Git history rewrites with human confirmation
    if re.search(r"\bgit\s+(push\s+.*--force|push\s+-f\b|reset\s+--hard\b|clean\s+-[a-zA-Z]*f)", s):
        return {
            "decision": "force_ask",
            "reason": "Destructive Git operation (`push --force` / `reset --hard` / `clean -f`) requires human confirmation.",
        }

    # 9. Enforce active EVAL_PROTOCOL.lock.json against shell overwrites/deletions (v2 CoE I2 guard)
    lock_file, locked_set = find_active_eval_lock(cwd)
    if lock_file is not None and locked_set:
        proj_root = lock_file.parent
        for lp_str in locked_set:
            lp = Path(lp_str)
            candidates = {lp_str, lp.name}
            try:
                candidates.add(str(lp.relative_to(proj_root)))
            except ValueError:
                pass
            if any(c and c in s for c in candidates):
                if re.search(r"\b(rm|mv|cp|truncate|sed\s+-i|perl\s+-i)\b", s) or re.search(r"(>|>>)\s*[^\s]*" + re.escape(lp.name), s):
                    return {
                        "decision": "deny",
                        "reason": (
                            f"Blocked by CoE Specification Guard (I2): Shell mutation of locked evaluation file "
                            f"`{lp_str}` (locked by `{lock_file}`) is prohibited."
                        ),
                    }

    return ALLOW_DECISION


def main() -> int:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            sys.stdout.write(json.dumps(ALLOW_DECISION) + "\n")
            return 0
        payload = json.loads(raw)
        tool_call = payload.get("toolCall") or {}
        tool_name = str(tool_call.get("name") or "")
        args = tool_call.get("args") or {}
        cwd = str(payload.get("cwd") or USER_HOME)
        conv_id = str(payload.get("conversationId") or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
        ctx = build_guard_context()

        result: dict[str, Any] = ALLOW_DECISION
        if tool_name in ("write_file", "edit_file"):
            target = norm_path(str(args.get("Path") or ""), cwd)
            retired_blk = find_retired_generation_block(target, conv_id)
            result = retired_blk if retired_blk else check_file_mutation(target, ctx)
        elif tool_name == "run_command":
            cmd = str(args.get("CommandLine") or "")
            retired_blk = find_retired_generation_block(cwd, conv_id)
            if retired_blk and not re.search(r"^\s*(git\s+status|python3\s+\S*(project_doctor|session_handoff)\.py\s+status)\b", cmd):
                result = retired_blk
            else:
                result = check_shell_command(cmd, cwd, ctx)

        if result.get("decision") != "allow":
            log_event(str(result.get("decision")), tool_name, str(result.get("reason", "")))
        sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
        sys.stdout.flush()
        return 0
    except Exception as exc:
        log_event("error_allow", "unknown", str(exc))
        sys.stdout.write(json.dumps(ALLOW_DECISION) + "\n")
        sys.stdout.flush()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
