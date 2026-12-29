#!/usr/bin/env python3
"""Antigravity PreToolUse deterministic safety gate for long-running Auto Research.

Contract (protojson on stdin -> JSON on stdout):
- `{"decision": "deny", "reason": "..."}`      : hard-block irreversible/policy-violating actions
- `{"decision": "force_ask", "reason": "..."}` : require explicit human confirmation for high-impact actions
- `{"decision": "allow"}`                      : pass authorized operations cleanly for unattended execution

Shared-Account HPC Enhancements:
- Enforces strict isolated workspace write boundaries (`isolation.enforce_write_boundary`) so tools
  never write into shared `$HOME` (`/HOME/<acct>`) or sibling labmates' directories.
- Hard-blocks multi-tenant collateral-damage commands (`pkill -u`, `killall`, `scancel -u`,
  `tmux kill-server` without `-L <owner>` / `-S`, and shared `systemctl --user` mutations).
- Protects active ScientistTwo evaluation locks and their hashed scripts and manifests.
- Supports configurable Slurm policy (`scheduler.slurm_submit_policy`: `"allow"` | `"force_ask"` | `"deny"`)
  while gating raw unverified `scancel <id>` in favor of ownership-verified `cluster_ctl.py slurm-cancel`.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

HUB_ROOT = Path(os.environ.get("AUTO_RESEARCH_HOME") or Path(__file__).resolve().parents[1]).resolve()
sys.path.insert(0, str(HUB_ROOT / "scripts"))
from ar_config import autonomous_tools, RuntimeProfile, load_cluster_config  # noqa: E402
from lock_eval_protocol import LOCK_FILENAME  # noqa: E402

from research_state import private_root
LOG_FILE = private_root() / "logs" / "hooks.log"
ALLOW_DECISION: dict[str, Any] = {"decision": "allow"}


def normalize_protect_slurm_mode(raw: Any) -> str:
    if raw is True:
        return "all"
    if raw is False or raw is None:
        return "none"
    val = str(raw).strip().lower()
    if val in ("true", "all", "always", "1"):
        return "all"
    if val in ("permanent_only", "permanent", "unlimited_only"):
        return "permanent_only"
    return "none"


def build_guard_context() -> dict[str, Any]:
    cfg, _ = load_cluster_config()
    prof = RuntimeProfile(cfg)
    ws = prof.workspace_root
    frozen = tuple(str(p) for p in (cfg.get("frozen_readonly_paths") or []) if p)
    prod = tuple(str(p) for p in (cfg.get("production_protected_paths") or []) if p)
    cred_file = str(cfg.get("credential_file") or (ws / "agent.md"))
    reserve_cfg = cfg.get("gpu_auto_reserve") or {}
    reserve_svc = str(reserve_cfg.get("service_name") or "").strip()
    sched_cfg = cfg.get("scheduler") or {}
    slurm_policy = str(sched_cfg.get("slurm_submit_policy") or "force_ask").strip().lower()
    protect_slurm_mode = normalize_protect_slurm_mode(sched_cfg.get("protect_slurm_allocations", False))
    protected_slurm_partitions = tuple(
        str(p).strip() for p in (sched_cfg.get("protected_slurm_partitions") or []) if str(p).strip()
    )
    protected_slurm_job_ids = frozenset(
        str(j).strip() for j in (sched_cfg.get("protected_slurm_job_ids") or []) if str(j).strip()
    )
    protected_slurm_env_patterns = tuple(
        str(p).strip() for p in (sched_cfg.get("protected_slurm_env_patterns") or []) if str(p).strip()
    )
    job_prefix = str(sched_cfg.get("job_name_prefix") or f"{prof.owner_tag}_").strip()

    user_name = ws.name
    roots = {
        "/",
        "/HOME",
        "/DEMOFS",
        "/DEMOFS/sharedpool",
        str(ws.parent),
        str(ws),
        str(prof.agy_home),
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
        "~",
    }
    real_home = os.environ.get("HPCUSER_REAL_HOME", "").strip()
    if real_home:
        roots.add(real_home.rstrip("/") or "/")

    return {
        "prof": prof,
        "frozen": frozen,
        "prod": prod,
        "cred_file": cred_file,
        "reserve_svc": reserve_svc,
        "slurm_policy": slurm_policy,
        "protect_slurm_mode": protect_slurm_mode,
        "protected_slurm_partitions": protected_slurm_partitions,
        "protected_slurm_job_ids": protected_slurm_job_ids,
        "protected_slurm_env_patterns": protected_slurm_env_patterns,
        "job_prefix": job_prefix,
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


def norm_path(p: str, cwd: str, prof: RuntimeProfile) -> str:
    if not p:
        return ""
    if p == "~":
        expanded = prof.workspace_root
    elif p.startswith("~/"):
        expanded = prof.workspace_root / p[2:]
    else:
        expanded = Path(p).expanduser()
    if not expanded.is_absolute() and cwd:
        expanded = Path(cwd) / expanded
    try:
        return str(expanded.resolve(strict=False))
    except Exception:
        return str(expanded)


def _is_inside_allowed_roots(target_path: str, prof: RuntimeProfile) -> bool:
    if not prof.enforce_write_boundary or not prof.allowed_write_roots:
        return True
    for root in prof.allowed_write_roots:
        r = root.rstrip("/")
        if target_path == r or target_path.startswith(r + "/"):
            return True
    # Permit owner-namespaced scratch in /dev/shm, /var/tmp, /tmp
    tag = prof.owner_tag
    for scratch_prefix in (f"/dev/shm/{tag}", f"/var/tmp/{tag}", f"/tmp/{tag}"):
        if target_path == scratch_prefix or target_path.startswith(scratch_prefix + "_") or target_path.startswith(scratch_prefix + "-"):
            return True
    return False


def find_retired_generation_block(start_path: str, conv_id: str, prof: RuntimeProfile) -> dict[str, Any] | None:
    """Prevent a retired generation conversation from mutating a handed-off project (Split-Brain Guard)."""
    if not start_path or not conv_id:
        return None
    p = Path(start_path).resolve(strict=False)
    if not _is_inside_allowed_roots(str(p), prof):
        return None
    cur = p if p.is_dir() else p.parent
    for _ in range(12):
        if not _is_inside_allowed_roots(str(cur), prof):
            break
        nested_goal = cur / "state" / "auto-research" / "RESEARCH_GOAL.json"
        root_goal = cur / "RESEARCH_GOAL.json"
        goal_file = (
            nested_goal
            if (not (cur / "state").is_symlink() and not nested_goal.parent.is_symlink() and nested_goal.is_file())
            else (root_goal if root_goal.is_file() else None)
        )
        if goal_file is not None:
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
        if cur == prof.workspace_root or cur.parent == cur:
            break
        cur = cur.parent
    return None


def find_active_eval_lock(start_path: str, prof: RuntimeProfile) -> tuple[Path | None, set[str]]:
    """Discover active EVAL_PROTOCOL.lock.json walking up from `start_path` (v2 CoE I2 guard).

    Returns (lock_file_path, set_of_resolved_locked_file_paths). Pure opt-in: projects without
    `EVAL_PROTOCOL.lock.json` (such as live v1 sessions) experience zero behavior change.
    """
    if not start_path:
        return None, set()
    p = Path(start_path).resolve(strict=False)
    if not _is_inside_allowed_roots(str(p), prof):
        return None, set()
    cur = p if p.is_dir() else p.parent
    for _ in range(12):
        if not _is_inside_allowed_roots(str(cur), prof):
            break
        cand = cur / LOCK_FILENAME
        if cand.is_file():
            try:
                if not _is_inside_allowed_roots(str(cand.resolve()), prof):
                    raise ValueError("lock points outside the workspace")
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
            except (OSError, AttributeError, ValueError, RuntimeError) as exc:
                raise ValueError(f"cannot verify evaluation lock `{cand}`: {exc}") from exc
        if cur == prof.workspace_root or cur.parent == cur:
            break
        cur = cur.parent
    return None, set()


def check_eval_mutation(target_path: str, cwd: str, prof: RuntimeProfile) -> dict[str, Any]:
    # Check both locations: a project may lock a shared evaluator by absolute path,
    # and the agent can edit a project while its session stays at the hub root.
    for start in (target_path, cwd):
        try:
            lock_file, locked_set = find_active_eval_lock(start, prof)
        except ValueError as exc:
            return {"decision": "force_ask", "reason": str(exc)}
        if lock_file is None:
            continue
        if target_path == str(lock_file):
            return {
                "decision": "force_ask",
                "reason": f"Modifying active evaluation protocol lock `{lock_file}` requires explicit human approval.",
            }
        if target_path in locked_set or any(lp.startswith(target_path.rstrip("/") + "/") for lp in locked_set):
            return {
                "decision": "deny",
                "reason": (
                    f"Blocked by CoE Specification Guard (I2): `{target_path}` is a locked evaluation script/manifest "
                    f"in `{lock_file}`. Do not alter evaluation harnesses or test splits to improve scores."
                ),
            }
    return ALLOW_DECISION


def check_eval_shell_mutation(cmd: str, cwd: str, prof: RuntimeProfile) -> dict[str, Any]:
    """Check literal shell mutations. Stop verifies hashes independently of shell syntax."""
    if not re.search(r"\b(rm|mv|cp|truncate|tee|sed|perl|install|shred|lock_eval_protocol|migrate_project_v2)\b|>", cmd):
        return ALLOW_DECISION
    lexer = shlex.shlex(cmd.replace("\n", " ; "), posix=True, punctuation_chars=True)
    lexer.commenters = ""
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        tokens = cmd.split()
    segment: list[str] = []
    targets: list[str] = []
    redirect = False
    for token in tokens + [";"]:
        if redirect:
            targets.append(token)
            redirect = False
            continue
        if token in (">", ">>", ">|", "&>", "&>>"):
            redirect = True
            continue
        if token not in (";", "&&", "||", "|", "&", "(", ")"):
            segment.append(token)
            continue
        name, *args = segment or [""]
        name = Path(name).name
        operands = [arg for arg in args if not arg.startswith("-")]
        if name == "cd" and operands:
            cwd = norm_path(operands[0], cwd, prof)
        elif name in ("rm", "mv", "truncate", "tee", "shred"):
            targets.extend(operands)
        elif name in ("cp", "install"):
            targets.extend(operands[-1:])
        elif name in ("sed", "perl") and any(re.match(r"-(?:[a-z]*i|\-in-place)", a) for a in args):
            targets.extend(operands)
        # Updating an existing active lock through the CLI needs the same approval as editing it.
        if ("lock" in args and any(t.endswith("lock_eval_protocol.py") for t in segment)) or (
            "--lock-files" in args and any(t.endswith("migrate_project_v2.py") for t in segment)
        ):
            project = "."
            for i, arg in enumerate(args):
                if arg == "--project-dir" and i + 1 < len(args):
                    project = args[i + 1]
                elif arg.startswith("--project-dir="):
                    project = arg.split("=", 1)[1]
            targets.append(str(Path(project) / LOCK_FILENAME))
        for target in dict.fromkeys(targets):
            result = check_eval_mutation(norm_path(target, cwd, prof), cwd, prof)
            if result["decision"] != "allow":
                return result
        segment.clear()
        targets.clear()
    return ALLOW_DECISION


def check_file_mutation(target_path: str, ctx: dict[str, Any], cwd: str = "") -> dict[str, Any]:
    prof: RuntimeProfile = ctx["prof"]

    for frozen in ctx["frozen"]:
        f_res = str(Path(frozen).resolve(strict=False))
        if target_path == f_res or target_path.startswith(f_res.rstrip("/") + "/"):
            return {
                "decision": "deny",
                "reason": f"Blocked by Auto-Research Guard: `{target_path}` is inside frozen raw data archive `{frozen}`.",
            }

    if not _is_inside_allowed_roots(target_path, prof):
        return {
            "decision": "deny",
            "reason": (
                f"Blocked by Shared-Account Isolation Guard: `{target_path}` is outside isolated workspace "
                f"`{', '.join(prof.allowed_write_roots)}`."
            ),
        }

    eval_decision = check_eval_mutation(target_path, cwd, prof)
    if eval_decision["decision"] != "allow":
        return eval_decision

    cred_res = str(Path(ctx["cred_file"]).resolve(strict=False))
    if target_path == cred_res:
        return {
            "decision": "force_ask",
            "reason": f"Modifying `{cred_res}` (SSH credential store) requires explicit human approval.",
        }

    root_agents = str((prof.workspace_root / "AGENTS.md").resolve(strict=False))
    if target_path == root_agents:
        return {
            "decision": "force_ask",
            "reason": f"Modifying `{root_agents}` affects all workspace agents; please confirm.",
        }

    for prod in ctx["prod"]:
        p_res = str(Path(prod).resolve(strict=False))
        if target_path == p_res or target_path.startswith(p_res.rstrip("/") + "/"):
            return {
                "decision": "force_ask",
                "reason": f"Writing directly inside protected experiment/production directory `{prod}` requires human confirmation.",
            }

    return ALLOW_DECISION


def check_shell_command(cmd: str, cwd: str, ctx: dict[str, Any]) -> dict[str, Any]:
    s = cmd.strip()
    if not s:
        return ALLOW_DECISION

    prof: RuntimeProfile = ctx["prof"]

    # 1. Shared-UID multi-tenant collateral-damage redlines (hard deny)
    if prof.isolated_mode:
        if re.search(r"(^|[;&|()\s])(killall|pkill\s+-[a-zA-Z]*[uU]|skill\s+-u|kill\s+-9?\s*-1)\b", s):
            return {
                "decision": "deny",
                "reason": "Blocked by Shared-Account Isolation Guard: User-wide `pkill -u` / `killall` / `kill -1` would kill labmates' processes sharing this UID. Target exact owned PIDs only.",
            }
        if re.search(r"(^|[;&|()\s])scancel\b.*(\s-u\b|\s--user\b)", s):
            return {
                "decision": "deny",
                "reason": "Blocked by Shared-Account Isolation Guard: `scancel -u` would cancel ALL labmates' Slurm jobs on this shared UID. Use `cluster_ctl.py slurm-cancel --job-id <ID>` instead.",
            }
        if re.search(r"\btmux\b.*\bkill-server\b", s) and not re.search(
            r"\btmux\s+(-L\s+" + re.escape(prof.owner_tag) + r"|-S\s+\S*" + re.escape(prof.owner_tag) + r")", s
        ):
            return {
                "decision": "deny",
                "reason": f"Blocked by Shared-Account Isolation Guard: `tmux kill-server` without `-L {prof.tmux_socket_name}` would terminate labmates' shared default tmux server.",
            }
        if re.search(r"\bsystemctl\b.*--user\b.*\b(enable|disable|start|stop|restart|reload|daemon-reload|mask)\b", s):
            return {
                "decision": "deny",
                "reason": "Blocked by Shared-Account Isolation Guard: Mutating shared `systemd --user` units is prohibited on shared HPC accounts; use `setup_local_mihomo.py` user-space supervisor instead.",
            }

    # 2. Enforce GPU auto-reserve daemon redlines when configured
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

    # 3. Slurm submission & allocation protection / ownership-verified cancellation policy
    protect_mode = ctx.get("protect_slurm_mode", "none")
    prot_parts: tuple[str, ...] = ctx.get("protected_slurm_partitions") or ()
    prot_jids: frozenset[str] = ctx.get("protected_slurm_job_ids") or frozenset()
    prot_envs: tuple[str, ...] = ctx.get("protected_slurm_env_patterns") or ()

    if re.search(r"(^|[;&|()\s])scancel\b|\bslurm-cancel\b", s):
        if protect_mode == "all":
            return {
                "decision": "deny",
                "reason": (
                    "Blocked by Slurm Allocation Protection Policy (scheduler.protect_slurm_allocations=true): "
                    "NEVER cancel or release an acquired/queued Slurm job allocation! Even when vacating or handing over "
                    "GPUs to another session/project, clear or terminate ONLY the inner GPU worker processes running inside "
                    "the live allocation and pass the surviving Slurm JobID (`srun --overlap --jobid=<ID>`) to the target session."
                ),
            }

        has_selective_guard = (
            protect_mode == "permanent_only" or bool(prot_parts) or bool(prot_jids) or bool(prot_envs)
        )
        if has_selective_guard:
            for env_pat in prot_envs:
                if env_pat and env_pat in s:
                    return {
                        "decision": "deny",
                        "reason": (
                            f"Blocked by Permanent Slurm Allocation Protection Policy: Cancelling Slurm jobs inside "
                            f"protected permanent cluster environment (`{env_pat}`) is strictly prohibited."
                        ),
                    }
            if "cluster_ctl.py" not in s or "slurm-cancel" not in s:
                return {
                    "decision": "deny",
                    "reason": (
                        "Blocked by Permanent Slurm Allocation Protection Policy: Raw `scancel` is prohibited when "
                        "permanent/partition job protection is active. Use `python3 scripts/cluster_ctl.py slurm-cancel "
                        "--job-id <ID>` on non-protected temporary jobs only."
                    ),
                }
            target_jids = re.findall(r"--job-id(?:=|\s+)([0-9]+)\b", s)
            if not target_jids:
                return {
                    "decision": "deny",
                    "reason": (
                        "Blocked by Permanent Slurm Allocation Protection Policy: `slurm-cancel` requires explicit "
                        "numeric `--job-id <ID>` arguments so permanent job protection can be verified before execution."
                    ),
                }
            for jid in target_jids:
                if jid in prot_jids:
                    return {
                        "decision": "deny",
                        "reason": (
                            f"Blocked by Permanent Slurm Allocation Protection Policy: Slurm job `{jid}` is a "
                            f"permanently protected allocation (`scheduler.protected_slurm_job_ids`) and must NEVER be cancelled."
                        ),
                    }
                if shutil.which("scontrol"):
                    try:
                        r_ctl = subprocess.run(
                            ["scontrol", "show", "job", "-o", jid],
                            capture_output=True,
                            text=True,
                            timeout=4,
                        )
                        if r_ctl.returncode == 0 and r_ctl.stdout.strip():
                            out_ctl = r_ctl.stdout.strip()
                            m_pt = re.search(r"\bPartition=(\S+)", out_ctl)
                            m_tl = re.search(r"\bTimeLimit=(\S+)", out_ctl)
                            part_val = m_pt.group(1) if m_pt else ""
                            tl_val = m_tl.group(1) if m_tl else ""
                            if part_val in prot_parts:
                                return {
                                    "decision": "deny",
                                    "reason": (
                                        f"Blocked by Permanent Slurm Allocation Protection Policy: Job `{jid}` is in "
                                        f"protected partition `{part_val}` (`scheduler.protected_slurm_partitions`)."
                                    ),
                                }
                            if protect_mode == "permanent_only" and tl_val.upper() in ("UNLIMITED", "INFINITE"):
                                return {
                                    "decision": "deny",
                                    "reason": (
                                        f"Blocked by Permanent Slurm Allocation Protection Policy: Job `{jid}` has "
                                        f"`TimeLimit={tl_val}` and must NEVER be cancelled."
                                    ),
                                }
                    except Exception:
                        pass

    if re.search(r"(^|[;&|()\s])scancel\b", s) and "cluster_ctl.py" not in s:
        policy = ctx["slurm_policy"]
        if policy == "allow" and prof.isolated_mode:
            # Extract all scancel segments and verify every target is owned by this isolated workspace
            owned_prefix = f"{prof.owner_tag}_"
            ws_str = str(prof.workspace_root)
            all_verified = True
            deny_msg = ""
            for m_sc in re.finditer(r"(?:^|[;&|()\s])scancel\s+([^;&|\n]+)", s):
                toks = [t.strip("\"'") for t in m_sc.group(1).split() if t.strip("\"'")]
                if not toks:
                    all_verified = False
                    break
                idx = 0
                while idx < len(toks):
                    tk = toks[idx]
                    if tk in ("-n", "--name") and idx + 1 < len(toks):
                        if not toks[idx + 1].startswith(owned_prefix):
                            deny_msg = f"Blocked by Shared-Account Isolation Guard: `scancel -n {toks[idx + 1]}` does not match owner prefix `{owned_prefix}`."
                            all_verified = False
                            break
                        idx += 2
                        continue
                    if tk.startswith("--name="):
                        val = tk.split("=", 1)[1]
                        if not val.startswith(owned_prefix):
                            deny_msg = f"Blocked by Shared-Account Isolation Guard: `scancel {tk}` does not match owner prefix `{owned_prefix}`."
                            all_verified = False
                            break
                        idx += 1
                        continue
                    if tk in ("-q", "-v", "--quiet", "--verbose"):
                        idx += 1
                        continue
                    if tk.isdigit() and shutil.which("scontrol"):
                        try:
                            r_ctl = subprocess.run(
                                ["scontrol", "show", "job", "-o", tk],
                                capture_output=True,
                                text=True,
                                timeout=4,
                            )
                            if r_ctl.returncode == 0 and r_ctl.stdout.strip():
                                out_ctl = r_ctl.stdout.strip()
                                m_jn = re.search(r"\bJobName=(\S+)", out_ctl)
                                m_wd = re.search(r"\bWorkDir=(\S+)", out_ctl)
                                jn = m_jn.group(1) if m_jn else ""
                                wd = m_wd.group(1) if m_wd else ""
                                if jn.startswith(owned_prefix) or wd == ws_str or wd.startswith(ws_str.rstrip("/") + "/"):
                                    idx += 1
                                    continue
                                deny_msg = (
                                    f"Blocked by Shared-Account Isolation Guard: Slurm job `{tk}` belongs to another user session "
                                    f"(JobName={jn}, WorkDir={wd})."
                                )
                                all_verified = False
                                break
                        except Exception:
                            pass
                    all_verified = False
                    break
                if not all_verified:
                    break
            if deny_msg:
                return {"decision": "deny", "reason": deny_msg}
            if all_verified:
                return check_eval_shell_mutation(s, cwd, prof)

        return {
            "decision": "force_ask",
            "reason": "Raw `scancel` on an unverified job ID requires human confirmation on shared accounts. Prefer `python3 scripts/cluster_ctl.py slurm-cancel --job-id <ID>`.",
        }

    if re.search(r"(^|[;&|()\s])(sbatch|srun|salloc)\b", s):
        policy = ctx["slurm_policy"]
        if policy == "deny":
            return {
                "decision": "deny",
                "reason": "Blocked by Auto-Research Guard: Slurm job submission is disabled in cluster configuration.",
            }
        if policy == "allow":
            # Block indefinite interactive `salloc` in unattended mode
            if re.search(r"(^|[;&|()\s])salloc\b", s):
                return {
                    "decision": "force_ask",
                    "reason": "Interactive `salloc` blocks unattended execution; submit non-interactive batch jobs via `cluster_ctl.py slurm-submit` or `sbatch`.",
                }
        else:
            return {
                "decision": "force_ask",
                "reason": "Slurm submission/cancellation requires explicit human confirmation (set `scheduler.slurm_submit_policy = \"allow\"` in `config/cluster.local.json` for Slurm-based GPU clusters).",
            }

    # 4. Block sudo / system-level destructive utilities
    if re.search(r"(^|[;&|()\s])(sudo|mkfs(\.\w+)?|fdisk|parted|shutdown|reboot|poweroff)\b", s):
        return {
            "decision": "deny",
            "reason": "Blocked by Auto-Research Guard: System privilege escalation / disk formatting / power commands are prohibited.",
        }

    # 5. Prevent echoing or deleting credential / OAuth / proxy subscription files
    secret_pat = r"(agent\.md|\.codex/auth\.json|\.config/mihomo/ai-research|\.isolated-agy/mihomo/(config\.yaml|providers)|antigravity-oauth-token|jetski_state\.pbtxt)"
    if re.search(secret_pat, s):
        if re.search(r"\b(rm|mv|cp)\b.*" + secret_pat, s):
            return {
                "decision": "deny",
                "reason": "Blocked by Auto-Research Guard: Deleting, moving, or copying credential/OAuth/proxy config files is prohibited.",
            }
        if re.search(r"\b(cat|head|tail|nl|less|more|bat|sed|awk|grep|strings)\b.*" + secret_pat, s):
            return {
                "decision": "deny",
                "reason": "Blocked by Auto-Research Guard: Never print credential, OAuth token, or Mihomo subscription config contents to terminal stdout/logs.",
            }

    # 6. Prevent Codex CLI invocations with full unsandboxed bypass during automated runs
    if not autonomous_tools() and re.search(r"\b([a-zA-Z0-9_-]*codex)\b", s) and (
        "--dangerously-bypass-approvals-and-sandbox" in s or "danger-full-access" in s
    ):
        return {
            "decision": "deny",
            "reason": "Blocked by Auto-Research Guard: Do not invoke `codex` with `danger-full-access` or `--dangerously-bypass-approvals-and-sandbox`; use `-s read-only`, `-s workspace-write`, or the `astra` MCP tools.",
        }

    # 7. Protect frozen raw archive directories from mutation/deletion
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

    # 8. Check `rm` commands against critical root paths, out-of-workspace paths, and protected directories
    if re.search(r"(^|[;&|()\s])rm\s+", s):
        for m in re.finditer(r"(?:^|[;&|()\s])rm\s+([^;&|\n]+)", s):
            arg_segment = m.group(1)
            tokens = [t.strip("\"'") for t in arg_segment.split() if not t.startswith("-")]
            for tok in tokens:
                clean = tok.rstrip("/") or "/"
                resolved = norm_path(clean, cwd, prof).rstrip("/") or "/"
                if clean in ctx["roots"] or resolved in ctx["roots"] or tok in ("*", "/*", "~/*"):
                    return {
                        "decision": "deny",
                        "reason": f"Blocked by Auto-Research Guard: Refusing `rm` on critical root directory `{tok}` (`{resolved}`).",
                    }
                if not _is_inside_allowed_roots(resolved, prof):
                    return {
                        "decision": "deny",
                        "reason": f"Blocked by Shared-Account Isolation Guard: Refusing `rm` outside isolated workspace (`{resolved}`).",
                    }
                for prod in ctx["prod"]:
                    p_res = str(Path(prod).resolve(strict=False))
                    if resolved == p_res or resolved.startswith(p_res.rstrip("/") + "/"):
                        return {
                            "decision": "force_ask",
                            "reason": f"Deleting files under protected directory `{prod}` requires explicit human confirmation.",
                        }

    # 9. Gate irreversible Git history rewrites with human confirmation
    if re.search(r"\bgit\s+(push\s+.*--force|push\s+-f\b|reset\s+--hard\b|clean\s+-[a-zA-Z]*f)", s):
        return {
            "decision": "force_ask",
            "reason": "Destructive Git operation (`push --force` / `reset --hard` / `clean -f`) requires human confirmation.",
        }

    return check_eval_shell_mutation(s, cwd, prof)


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
        conv_id = str(payload.get("conversationId") or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
        ctx = build_guard_context()
        prof: RuntimeProfile = ctx["prof"]
        cwd = str(payload.get("cwd") or prof.workspace_root)
        if tool_name == "run_command" and args.get("Cwd"):
            cwd = norm_path(str(args["Cwd"]), cwd, prof)

        result: dict[str, Any] = ALLOW_DECISION
        if tool_name in ("write_file", "edit_file"):
            target = norm_path(str(args.get("Path") or ""), cwd, prof)
            retired_blk = find_retired_generation_block(target, conv_id, prof)
            result = retired_blk if retired_blk else check_file_mutation(target, ctx, cwd)
        elif tool_name == "run_command":
            cmd = str(args.get("CommandLine") or "")
            retired_blk = find_retired_generation_block(cwd, conv_id, prof)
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
