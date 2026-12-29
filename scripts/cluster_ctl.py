#!/usr/bin/env python3
"""Zero-echo multi-node GPU, Slurm queue, Lustre/RAM-disk, and job controller for Auto Research.

Supports two cluster execution topologies cleanly:
1. Shared-Account Slurm + Lustre HPC (`scheduler.mode = "slurm"`, e.g. `login01` + `gpu08`/`demo-gpu`/`ai`):
   - `status`: Reports Lustre/local disk capacity, Slurm partition states, separates OUR jobs
     (`JobName` starting with `<owner>_` or `WorkDir` inside `WORKSPACE_ROOT`) from labmates' jobs
     sharing the same Linux UID, and live-probes `nvidia-smi` + `/dev/shm` via isolated SSH on any
     compute node where we hold an active `RUNNING` Slurm allocation (`pam_slurm_adopt`).
   - `slurm-submit`: Generates & submits isolated `.sbatch` scripts with `<owner>_ar_` job-name prefix,
     `HF_HUB_OFFLINE=1` for air-gapped GPU nodes, per-job `/dev/shm/<owner>_${SLURM_JOB_ID}` RAM-disk
     compiler/temp cache with `trap` cleanup (protecting tiny `/tmp` loop disks & Lustre MDS),
     `--signal=B:USR1@300` pre-timeout checkpointing, and `--dependency` chaining for 2h queues.
   - `slurm-check` / `slurm-cancel`: Monitors Slurm state + Lustre logs, and strictly verifies workspace
     ownership before `scancel` so another labmate's job on a shared UID can NEVER be cancelled.
2. Direct Multi-Node SSH / Single-Node GPU Hosts (`status`, `recommend-gpus`, `exec`, `launch-bg`, `check-job`, `sync`).
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import contextlib
import datetime as dt
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

HUB_ROOT = Path(os.environ.get("AUTO_RESEARCH_HOME") or Path(__file__).resolve().parents[1]).resolve()
sys.path.insert(0, str(HUB_ROOT / "scripts"))
from ar_config import control_path, RuntimeProfile, load_cluster_config, project_path  # noqa: E402

CLUSTER_CFG, _ = load_cluster_config()
PROFILE = RuntimeProfile(CLUSTER_CFG)
USER_HOME = PROFILE.workspace_root

NODES: dict[str, dict[str, Any]] = CLUSTER_CFG.get("nodes") or {}
SCHED_CFG: dict[str, Any] = CLUSTER_CFG.get("scheduler") or {}
SCHED_MODE = str(SCHED_CFG.get("mode") or ("slurm" if (PROFILE.isolated_mode and shutil.which("sbatch")) else "ssh")).strip().lower()
JOB_PREFIX = str(SCHED_CFG.get("job_name_prefix") or f"{PROFILE.owner_tag}_ar_").strip()
OWNER_PREFIX = f"{PROFILE.owner_tag}_"

EXISTING_ASKPASS = Path(str(CLUSTER_CFG.get("ssh_askpass_helper") or "")) if CLUSTER_CFG.get("ssh_askpass_helper") else None
AGENT_CRED_FILE = Path(str(CLUSTER_CFG.get("credential_file") or (USER_HOME / "agent.md")))
PROD_ROOT = Path(str(CLUSTER_CFG.get("production_root") or "")) if CLUSTER_CFG.get("production_root") else None
FROZEN_RAW_PATHS = tuple(str(p) for p in (CLUSTER_CFG.get("frozen_readonly_paths") or []) if p)

RESERVE_CFG = CLUSTER_CFG.get("gpu_auto_reserve") or {}
RESERVE_HOST = str(RESERVE_CFG.get("host") or "").strip()
RESERVE_STATUS = str(RESERVE_CFG.get("status_file") or "").strip()
RESERVE_CTL = str(RESERVE_CFG.get("control_script") or "control.sh").strip()


def build_askpass_code(cred_path: Path) -> str:
    return f"""#!/usr/bin/env python3
import re, sys
from pathlib import Path
p = Path({json.dumps(str(cred_path))})
if not p.is_file():
    sys.exit(1)
text = p.read_text(encoding="utf-8", errors="replace")
for pat in (
    r"(?:密码|password|passwd|pwd)[^\\n:`]*[:：]\\s*`([^`\\n]+)`",
    r"(?:密码|password|passwd|pwd)[^\\n:]*[:：]\\s*(\\S+)",
    r"`([^`\\s]{{6,}})`",
):
    m = re.search(pat, text, flags=re.IGNORECASE)
    if m:
        sys.stdout.write(m.group(1).strip() + "\\n")
        sys.exit(0)
for ln in text.splitlines():
    s = ln.strip()
    if s and not s.startswith("#") and not s.startswith("-"):
        sys.stdout.write(s + "\\n")
        sys.exit(0)
sys.exit(1)
"""


def local_node_name() -> str:
    h = socket.gethostname().split(".")[0].strip()
    if h in NODES:
        return h
    try:
        ips = set(subprocess.check_output(["hostname", "-I"], text=True, timeout=3).split())
        for name, meta in NODES.items():
            if meta.get("ip") in ips:
                return name
    except Exception:
        pass
    return h


def base_ssh_args() -> list[str]:
    args = [
        "ssh",
        "-T",
        "-n",
        "-o",
        "ConnectTimeout=6",
        "-o",
        "StrictHostKeyChecking=accept-new",
    ]
    ssh_cfg = PROFILE.agy_home / ".ssh" / "config"
    if PROFILE.isolated_mode:
        # OpenSSH computes ~ from the account database even if HOME is isolated.
        if ssh_cfg.is_file():
            args.extend(["-F", str(ssh_cfg)])
        else:
            args.extend(["-o", f"UserKnownHostsFile={ssh_cfg.parent / 'known_hosts'}"])
    return args


@contextlib.contextmanager
def askpass_env():
    """Yield an isolated environment dict configured with a zero-echo SSH_ASKPASS helper."""
    env = PROFILE.build_isolated_env()
    if EXISTING_ASKPASS and EXISTING_ASKPASS.is_file() and os.access(EXISTING_ASKPASS, os.X_OK):
        env.update(
            SSH_ASKPASS=str(EXISTING_ASKPASS),
            SSH_ASKPASS_REQUIRE="force",
            DISPLAY=env.get("DISPLAY") or "auto-research:0",
        )
        yield env
        return

    tmp_root = PROFILE.ensure_isolated_tmp()
    with tempfile.TemporaryDirectory(prefix="ar_askpass_", dir=str(tmp_root)) as tmpdir:
        helper = Path(tmpdir) / "askpass.py"
        helper.write_text(build_askpass_code(AGENT_CRED_FILE), encoding="utf-8")
        os.chmod(helper, 0o700)
        env.update(
            SSH_ASKPASS=str(helper),
            SSH_ASKPASS_REQUIRE="force",
            DISPLAY=env.get("DISPLAY") or "auto-research:0",
        )
        yield env


def run_on_node(node: str, remote_bash: str, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    here = local_node_name()
    node_meta = NODES.get(node) or {"ip": node, "user": os.environ.get("USER") or USER_HOME.name}
    env_iso = PROFILE.build_isolated_env()

    if here == node or node_meta.get("ip") in ("127.0.0.1", "localhost"):
        return subprocess.run(
            ["bash", "-c" if PROFILE.isolated_mode else "-lc", remote_bash],
            capture_output=True,
            text=True,
            env=env_iso,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )

    target = f"{node_meta['user']}@{node_meta['ip']}" if node_meta.get("user") else str(node_meta["ip"])
    if PROFILE.isolated_mode:
        # SSH does not forward the local environment. Export only non-secret isolation settings.
        keys = ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
                "TMPDIR", "PIP_CACHE_DIR", "UV_CACHE_DIR", "HF_HOME", "NPM_CONFIG_CACHE")
        exports = " ".join(f"{key}={shlex.quote(env_iso[key])}" for key in keys)
        remote_bash = (f"export {exports}\ncd -- {shlex.quote(str(PROFILE.workspace_root))} || exit 1\n"
                       + remote_bash)
    b64_script = base64.b64encode(remote_bash.encode("utf-8")).decode("ascii")
    remote_entry = f"echo {b64_script} | base64 -d | bash"
    ssh_base = base_ssh_args()
    batch_cmd = ssh_base + ["-o", "BatchMode=yes", target, remote_entry]
    r1 = subprocess.run(
        batch_cmd,
        capture_output=True,
        text=True,
        env=env_iso,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
    )
    if r1.returncode == 0:
        return r1

    # Never replay a remote program after an ambiguous disconnect, PAM denial or command failure.
    if (r1.returncode != 255 or f"{target}: Permission denied" not in (r1.stderr or "")
            or "no active jobs on this node" in (r1.stderr or "")):
        return r1

    if not AGENT_CRED_FILE.is_file() and not (EXISTING_ASKPASS and EXISTING_ASKPASS.is_file()):
        return r1

    with askpass_env() as env:
        ask_cmd = ssh_base + [
            "-o",
            "NumberOfPasswordPrompts=1",
            target,
            remote_entry,
        ]
        return subprocess.run(
            ask_cmd,
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )


REMOTE_PROBE_PY = r"""
import csv, json, os, shutil, socket, subprocess
from pathlib import Path

disks = __DISKS__
reserve_status_str = __RESERVE_STATUS__
out = {
    "hostname": socket.gethostname().split(".")[0],
    "gpus": [],
    "disks": [],
    "auto_reserve": None,
}

if reserve_status_str:
    rp = Path(reserve_status_str)
    if rp.is_file():
        try:
            out["auto_reserve"] = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as e:
            out["auto_reserve_error"] = str(e)

if shutil.which("nvidia-smi"):
    try:
        raw_g = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=index,uuid,name,memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
            text=True, timeout=8
        )
        by_uuid = {}
        for row in csv.reader(raw_g.splitlines(), skipinitialspace=True):
            if len(row) < 6:
                continue
            item = {
                "index": int(row[0]),
                "uuid": row[1],
                "name": row[2],
                "used_mib": int(row[3]),
                "total_mib": int(row[4]),
                "util_pct": int(row[5]),
                "pids": [],
            }
            by_uuid[item["uuid"]] = item
            out["gpus"].append(item)
        raw_p = subprocess.check_output(
            ["nvidia-smi", "--query-compute-apps=gpu_uuid,pid,used_gpu_memory", "--format=csv,noheader,nounits"],
            text=True, timeout=8
        )
        for row in csv.reader(raw_p.splitlines(), skipinitialspace=True):
            if len(row) >= 2 and row[0] in by_uuid:
                by_uuid[row[0]]["pids"].append(int(row[1]))
        for g in out["gpus"]:
            g["idle"] = (g["used_mib"] <= 1024 and g["util_pct"] <= 10 and len(g["pids"]) == 0)
    except Exception as e:
        out["gpu_error"] = str(e)

for d in disks:
    if not os.path.exists(d):
        continue
    try:
        df_b = subprocess.check_output(["df", "-BG", "--output=size,used,avail,pcent,target", d], text=True, timeout=5).splitlines()[-1].split()
        df_i = subprocess.check_output(["df", "--output=ipcent", d], text=True, timeout=5).splitlines()[-1].strip()
        out["disks"].append({
            "path": d,
            "size_gb": int(df_b[0].rstrip("G")),
            "used_gb": int(df_b[1].rstrip("G")),
            "avail_gb": int(df_b[2].rstrip("G")),
            "use_pct": df_b[3],
            "inode_pct": df_i,
        })
    except Exception:
        pass

print(json.dumps(out))
"""


def load_production_reservations() -> dict[str, set[int]]:
    reserved: dict[str, set[int]] = {n: set() for n in NODES}
    if not PROD_ROOT:
        return reserved
    dep_file = PROD_ROOT / "deployment.json"
    if not dep_file.is_file():
        return reserved
    try:
        dep = json.loads(dep_file.read_text(encoding="utf-8"))
        owners = dep.get("region_owners") or {}
        for region, owner in owners.items():
            for fname in (f"{region}-service.json", f"{region}-auxiliary-device.json"):
                svc_file = PROD_ROOT / "runtime" / fname
                if svc_file.is_file() and owner in reserved:
                    svc = json.loads(svc_file.read_text(encoding="utf-8"))
                    if svc.get("state") in ("running", "active", "starting", None):
                        for g in svc.get("gpus") or []:
                            reserved[owner].add(int(g))
                        if isinstance(svc.get("gpu"), int):
                            reserved[owner].add(int(svc["gpu"]))
    except Exception:
        pass
    return reserved


def query_slurm_overview() -> dict[str, Any]:
    """Inspect Slurm partitions and separate OUR jobs from shared-account labmates' jobs."""
    info: dict[str, Any] = {
        "available": False,
        "partitions": [],
        "our_jobs": [],
        "other_shared_uid_jobs_count": 0,
        "allocated_our_nodes": [],
    }
    if not shutil.which("squeue"):
        return info

    info["available"] = True
    ws_str = str(PROFILE.workspace_root)
    acct_user = os.environ.get("USER") or ""

    # 1. Partition summary
    if shutil.which("sinfo"):
        target_parts = list((SCHED_CFG.get("partitions") or {}).keys()) or ["temp", "demo-gpu", "ai"]
        try:
            r_si = subprocess.run(
                ["sinfo", "-p", ",".join(target_parts), "-h", "-o", "%P|%a|%l|%D|%T|%N"],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if r_si.returncode == 0:
                for ln in r_si.stdout.splitlines():
                    cols = ln.strip().split("|")
                    if len(cols) >= 6:
                        info["partitions"].append(
                            {
                                "partition": cols[0].rstrip("*"),
                                "avail": cols[1],
                                "timelimit": cols[2],
                                "nodes": int(cols[3]) if cols[3].isdigit() else cols[3],
                                "state": cols[4],
                                "nodelist": cols[5],
                            }
                        )
        except Exception:
            pass

    # 2. User jobs on shared UID: classify strictly by WorkDir (`%Z`) or owner prefix (`%j`)
    try:
        cmd_sq = ["squeue", "-h", "-o", "%i|%P|%j|%T|%M|%D|%R|%Z"]
        if acct_user:
            cmd_sq[1:1] = ["-u", acct_user]
        r_sq = subprocess.run(cmd_sq, capture_output=True, text=True, timeout=8)
        alloc_nodes: set[str] = set()
        if r_sq.returncode == 0:
            for ln in r_sq.stdout.splitlines():
                cols = ln.strip().split("|", 7)
                if len(cols) < 8:
                    continue
                jid, part, jname, state, elapsed, nnodes, nodelist, workdir = cols
                is_ours = (
                    jname.startswith(OWNER_PREFIX)
                    or jname.startswith(JOB_PREFIX)
                    or workdir == ws_str
                    or workdir.startswith(ws_str.rstrip("/") + "/")
                )
                if is_ours:
                    info["our_jobs"].append(
                        {
                            "job_id": jid,
                            "partition": part,
                            "name": jname,
                            "state": state,
                            "elapsed": elapsed,
                            "nodes": nnodes,
                            "nodelist_or_reason": nodelist,
                            "workdir": workdir,
                        }
                    )
                    if state == "RUNNING" and nodelist and not nodelist.startswith("("):
                        for tok in nodelist.split(","):
                            tok = tok.strip()
                            if tok and "[" not in tok:
                                alloc_nodes.add(tok)
                else:
                    info["other_shared_uid_jobs_count"] += 1
        info["allocated_our_nodes"] = sorted(alloc_nodes)
    except Exception as exc:
        info["error"] = str(exc)

    return info


def verify_slurm_job_ownership(job_id: str) -> tuple[bool, str]:
    """Verify via `scontrol show job` (or local ledger) that `job_id` belongs to `PROFILE.workspace_root`."""
    ws_str = str(PROFILE.workspace_root)
    if shutil.which("scontrol"):
        try:
            r = subprocess.run(
                ["scontrol", "show", "job", "-o", str(job_id)],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if r.returncode == 0 and r.stdout.strip():
                txt = r.stdout.strip()
                m_name = re.search(r"\bJobName=(\S+)", txt)
                m_wdir = re.search(r"\bWorkDir=(\S+)", txt)
                m_cmd = re.search(r"\bCommand=(\S+)", txt)
                jname = m_name.group(1) if m_name else ""
                wdir = m_wdir.group(1) if m_wdir else ""
                jcmd = m_cmd.group(1) if m_cmd else ""
                if (
                    jname.startswith(OWNER_PREFIX)
                    or jname.startswith(JOB_PREFIX)
                    or wdir == ws_str
                    or wdir.startswith(ws_str.rstrip("/") + "/")
                    or jcmd.startswith(ws_str.rstrip("/") + "/")
                ):
                    return True, f"Verified owned job `{job_id}` (name={jname}, workdir={wdir})"
                return (
                    False,
                    f"REFUSING to touch Slurm job `{job_id}`: belongs to another shared-UID session "
                    f"(JobName={jname}, WorkDir={wdir}, expected under `{ws_str}`).",
                )
        except Exception as exc:
            return False, f"Failed to query `scontrol show job {job_id}`: {exc}"
    return False, f"Cannot verify ownership of Slurm job `{job_id}` (`scontrol` unavailable or job not found)."


def probe_all_nodes(node_list: list[str]) -> dict[str, Any]:
    reserved = load_production_reservations()
    results: dict[str, Any] = {}

    def _one(n: str) -> dict[str, Any]:
        meta = NODES.get(n) or {"ip": n, "home": str(USER_HOME), "disks": [str(USER_HOME), "/dev/shm"]}
        r_stat = RESERVE_STATUS if (RESERVE_HOST and n == RESERVE_HOST) else ""
        script = REMOTE_PROBE_PY.replace("__DISKS__", json.dumps(meta.get("disks") or [str(USER_HOME)])).replace(
            "__RESERVE_STATUS__", json.dumps(r_stat)
        )
        cmd = f"python3 -c {shlex.quote(script)}"
        try:
            r = run_on_node(n, cmd, timeout=20)
            if r.returncode != 0:
                return {"node": n, "ok": False, "error": (r.stderr or r.stdout).strip()[-300:]}
            data = json.loads(r.stdout.strip().splitlines()[-1])
            prod_set = reserved.get(n, set())
            ar = data.get("auto_reserve") if (RESERVE_HOST and n == RESERVE_HOST) else None
            reserved_by_us = {int(x) for x in (ar.get("reserved_by_us") or [])} if isinstance(ar, dict) else set()
            excluded_set = {int(x) for x in (ar.get("excluded_gpus") or [])} if isinstance(ar, dict) else set()
            broker_info = (ar.get("broker") or {}) if isinstance(ar, dict) else {}
            broker_allocs = broker_info.get("allocations") or {}
            broker_grants = broker_info.get("grants") or {}
            broker_yields = broker_info.get("yield_requests") or {}
            broker_shields = broker_info.get("idle_shields") or {}
            broker_quotas = broker_info.get("target_quotas") or {}
            ar_owned = {int(x) for x in (broker_allocs.get("auto_research") or [])}

            for g in data.get("gpus", []):
                idx = g["index"]
                s_str = str(idx)
                shield_pid = (broker_shields.get(s_str) or {}).get("pid")
                real_pids = [p for p in g.get("pids", []) if p != shield_pid]
                granted_to = (broker_grants.get(s_str) or {}).get("consumer")
                yield_to = (broker_yields.get(s_str) or {}).get("to")

                g["prod_reserved"] = idx in prod_set
                g["reserved_by_us"] = idx in reserved_by_us
                g["excluded_in_use"] = idx in excluded_set
                g["broker_owner"] = next((c for c, gs in broker_allocs.items() if idx in gs), None)
                g["granted_to"] = granted_to
                g["yield_to"] = yield_to
                g["idle_shield_pid"] = shield_pid

                if n == RESERVE_HOST and "auto_research" not in broker_quotas:
                    g["available_for_research"] = False
                elif broker_info:
                    if idx in ar_owned:
                        g["available_for_research"] = (len(real_pids) == 0 and not yield_to and idx not in prod_set)
                    elif idx in prod_set or idx in excluded_set:
                        g["available_for_research"] = False
                    elif idx in reserved_by_us:
                        if granted_to == "auto_research":
                            g["available_for_research"] = True
                        elif granted_to is not None and granted_to != "auto_research":
                            g["available_for_research"] = False
                        else:
                            ar_quota = broker_quotas.get("auto_research", 0)
                            g["available_for_research"] = len(ar_owned) < ar_quota
                    else:
                        g["available_for_research"] = bool(g["idle"])
                else:
                    if idx in prod_set or idx in excluded_set:
                        g["available_for_research"] = False
                    elif idx in reserved_by_us:
                        g["available_for_research"] = True
                    else:
                        g["available_for_research"] = bool(g["idle"])
            data["node"] = n
            data["ip"] = meta.get("ip", n)
            data["home"] = meta.get("home", str(USER_HOME))
            data["ok"] = True
            return data
        except Exception as exc:
            return {"node": n, "ok": False, "error": str(exc)}

    if not node_list:
        return results
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(node_list))) as pool:
        futs = {n: pool.submit(_one, n) for n in node_list}
        for n in node_list:
            results[n] = futs[n].result()
    return results


def cmd_status(args: argparse.Namespace) -> int:
    slurm_info = query_slurm_overview() if (SCHED_MODE == "slurm" or shutil.which("squeue")) else {"available": False}
    raw_nodes = [x.strip() for x in args.nodes.split(",") if x.strip()]

    # In Slurm mode without explicit `--nodes`, probe local orchestrator + our currently RUNNING Slurm nodes
    if SCHED_MODE == "slurm" and args.nodes == ",".join(NODES.keys()):
        probe_targets: list[str] = []
        here = local_node_name()
        if here in NODES:
            probe_targets.append(here)
        for an in slurm_info.get("allocated_our_nodes") or []:
            if an not in probe_targets:
                probe_targets.append(an)
        node_list = probe_targets or [n for n in raw_nodes if n in NODES]
    else:
        node_list = [n for n in raw_nodes if (n in NODES or SCHED_MODE == "slurm")]

    data = probe_all_nodes(node_list)
    if args.json:
        out_json = {"scheduler_mode": SCHED_MODE, "nodes": data, "slurm": slurm_info}
        print(json.dumps(out_json, ensure_ascii=False, indent=2))
        return 0

    print(f"Local host: {local_node_name()} | Scheduler mode: {SCHED_MODE} | Isolated workspace: {PROFILE.workspace_root}")
    if slurm_info.get("available"):
        print("\n=== Slurm Partitions & Shared-Account Queue ===")
        for pt in slurm_info.get("partitions", []):
            print(
                f"  PART {pt['partition']:<10}: avail={pt['avail']} | limit={pt['timelimit']:<10} | "
                f"nodes={pt['nodes']} ({pt['state']}) | {pt['nodelist']}"
            )
        our_jobs = slurm_info.get("our_jobs", [])
        other_cnt = slurm_info.get("other_shared_uid_jobs_count", 0)
        print(
            f"  Queue Summary (`{os.environ.get('USER', '')}`): "
            f"OUR jobs (`{PROFILE.owner_tag}`): {len(our_jobs)} | "
            f"OTHER labmates' jobs on shared UID (DO NOT TOUCH): {other_cnt}"
        )
        for jb in our_jobs:
            print(
                f"    [OUR JOB {jb['job_id']}] {jb['name']:<26} | {jb['partition']:<8} | "
                f"{jb['state']:<9} | {jb['elapsed']:<8} | {jb['nodelist_or_reason']}"
            )

    for n in node_list:
        info = data[n]
        ip_lbl = (NODES.get(n) or {}).get("ip", n)
        if not info.get("ok"):
            print(f"\n[{n} ({ip_lbl})] UNREACHABLE / NO ACTIVE SLURM ALLOCATION: {info.get('error')}")
            continue
        free_gpus = [
            f"{g['index']}(standby)" if g.get("reserved_by_us") else str(g["index"])
            for g in info.get("gpus", [])
            if g.get("available_for_research")
        ]
        gpu_hdr = f"Claimable Research GPUs: [{','.join(free_gpus) if free_gpus else 'NONE'}]" if info.get("gpus") else "CPU/Login Orchestrator Node (0 local GPUs)"
        print(f"\n[{n} ({info['ip']}) | home={info['home']}] {gpu_hdr}")
        for g in info.get("gpus", []):
            owner = g.get("broker_owner")
            granted_to = g.get("granted_to")
            yield_to = g.get("yield_to")
            shield_pid = g.get("idle_shield_pid")
            real_pids = [p for p in (g.get("pids") or []) if p != shield_pid]
            if g.get("reserved_by_us"):
                if granted_to and granted_to != "auto_research":
                    tag = f"RESERVED_FOR_{granted_to.upper()} (priority slot — reserved for {granted_to})"
                else:
                    tag = f"RESERVED_BY_US (claimable for auto_research via `{RESERVE_CTL} acquire --consumer auto_research --gpus {g['index']}`)"
            elif owner == "auto_research":
                if yield_to:
                    tag = f"ALLOCATED_AUTO_RESEARCH (pids={real_pids} -> YIELD_ON_IDLE to '{yield_to}')"
                elif real_pids:
                    tag = f"ALLOCATED_AUTO_RESEARCH_BUSY (pids={real_pids})"
                elif shield_pid:
                    tag = f"ALLOCATED_AUTO_RESEARCH_IDLE (protected by idle_shield pid={shield_pid})"
                else:
                    tag = "ALLOCATED_AUTO_RESEARCH_IDLE"
            elif g.get("prod_reserved") or g.get("excluded_in_use"):
                who = f"owner={owner}" if owner else "production/active session"
                tag = f"EXCLUDED_IN_USE ({who} — do NOT touch)"
            elif g.get("idle"):
                tag = "IDLE"
            else:
                tag = f"BUSY(pids={g.get('pids')})"
            print(
                f"  GPU {g['index']}: {g['name']} | {g['used_mib']}/{g['total_mib']} MiB | "
                f"util={g['util_pct']}% | {tag}"
            )
        for d in info.get("disks", []):
            print(
                f"  DISK {d['path']:<48}: avail={d['avail_gb']}G / {d['size_gb']}G "
                f"(use={d['use_pct']}, inode={d['inode_pct']})"
            )
    return 0


def cmd_recommend_gpus(args: argparse.Namespace) -> int:
    if SCHED_MODE == "slurm":
        part_cfg = (SCHED_CFG.get("partitions") or {})
        def_part = str(SCHED_CFG.get("default_partition") or "temp")
        p_meta = part_cfg.get(def_part) or {}
        slurm_info = query_slurm_overview()
        ex_name = "demo_ar_exp01" if def_part == "temp" else f"{JOB_PREFIX}exp01"
        payload = {
            "ok": True,
            "scheduler_mode": "slurm",
            "recommended_partition": def_part,
            "recommended_nodelist": p_meta.get("nodes", ""),
            "gpu_model": p_meta.get("gpu_model", "NVIDIA A800 80GB"),
            "gpus_per_node": p_meta.get("gpus_per_node", 8),
            "max_wall": p_meta.get("max_wall", "01:55:00"),
            "exclusive": bool(p_meta.get("exclusive", True)),
            "shared_lustre_workspace": str(PROFILE.workspace_root),
            "compute_ramdisk": str(SCHED_CFG.get("compute_ramdisk_root") or "/dev/shm"),
            "compute_nodes_offline": bool(SCHED_CFG.get("compute_nodes_offline", True)),
            "active_our_jobs": len(slurm_info.get("our_jobs") or []),
            "other_shared_uid_jobs": slurm_info.get("other_shared_uid_jobs_count", 0),
            "submit_example": (
                f"python3 {HUB_ROOT}/scripts/cluster_ctl.py slurm-submit "
                f"--name {ex_name} --partition {def_part} --workdir <project_dir> --cmd 'python3 src/train.py'"
            ),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    prefer = [x.strip() for x in args.prefer.split(",") if x.strip() in NODES] or list(NODES)
    data = probe_all_nodes(prefer)
    best: dict[str, Any] | None = None

    for n in prefer:
        info = data.get(n) or {}
        if not info.get("ok"):
            continue
        avail_objs = sorted(
            [g for g in info.get("gpus", []) if g.get("available_for_research")],
            key=lambda g: (
                0 if g.get("broker_owner") == "auto_research" else (1 if g.get("granted_to") == "auto_research" else 2),
                g["index"],
            ),
        )
        data_disks = [
            d for d in info.get("disks", [])
            if (d["path"].startswith("/mnt/data") or d["path"] == str(PROFILE.workspace_root))
            and d["avail_gb"] >= args.min_free_gb
        ]
        if len(avail_objs) >= args.count and (data_disks or args.min_free_gb <= 0):
            chosen = avail_objs[: args.count]
            gpu_ids = [g["index"] for g in chosen]
            csv_ids = ",".join(str(i) for i in gpu_ids)
            user_name = NODES[n].get("user") or USER_HOME.name
            top_d = max(data_disks, key=lambda x: x["avail_gb"])["path"] if data_disks else info["home"]
            top_disk = top_d if top_d == str(PROFILE.workspace_root) else f"{top_d}/{user_name}"
            standby_ids = [str(g["index"]) for g in chosen if g.get("reserved_by_us")]
            best = {
                "node": n,
                "ip": info["ip"],
                "gpus": gpu_ids,
                "cuda_visible_devices": csv_ids,
                "recommended_data_dir": top_disk,
                "home": info["home"],
                "requires_standby_release": bool(standby_ids),
                "claim_cmd": f"{RESERVE_CTL} acquire --consumer auto_research --gpus {','.join(standby_ids)}" if standby_ids else None,
                "return_cmd": f"{RESERVE_CTL} watch --consumer auto_research --gpus {csv_ids}" if (RESERVE_HOST and n == RESERVE_HOST) else None,
            }
            break

    if not best:
        print(json.dumps({"ok": False, "reason": "No single node satisfied GPU count and free disk criteria."}, indent=2))
        return 1
    print(json.dumps({"ok": True, **best}, ensure_ascii=False, indent=2))
    return 0


def cmd_slurm_submit(args: argparse.Namespace) -> int:
    workdir = Path(args.workdir).expanduser().resolve()
    ws_str = str(PROFILE.workspace_root)
    if PROFILE.enforce_write_boundary and not (
        str(workdir) == ws_str or str(workdir).startswith(ws_str.rstrip("/") + "/")
    ):
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": f"`workdir` ({workdir}) must reside inside isolated workspace `{ws_str}`.",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 2

    raw_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", args.name.strip())
    is_gpu08 = (args.partition == "temp") or (args.nodelist == "gpu08") or (not args.nodelist and str(((SCHED_CFG.get("partitions") or {}).get(args.partition) or {}).get("nodes") or "") == "gpu08")
    if is_gpu08:
        # Standing order: gpu08 job names must stay neutral and NOT contain owner tag (`hpcuser`)
        owner_tag = OWNER_PREFIX.rstrip("_")
        clean_neutral = re.sub(rf"^{re.escape(OWNER_PREFIX)}(ar_)?", "", raw_name, flags=re.IGNORECASE)
        if owner_tag:
            clean_neutral = re.sub(rf"{re.escape(owner_tag)}_?", "", clean_neutral, flags=re.IGNORECASE).strip("_-")
        job_name = clean_neutral or "demo_ar_job"
    else:
        job_name = raw_name if raw_name.startswith(OWNER_PREFIX) else f"{JOB_PREFIX}{raw_name}"

    part_cfg = (SCHED_CFG.get("partitions") or {}).get(args.partition) or {}
    walltime = args.time or str(part_cfg.get("max_wall") or "01:55:00")
    nodelist = args.nodelist if args.nodelist is not None else str(part_cfg.get("nodes") or "")
    exclusive = args.exclusive or bool(part_cfg.get("exclusive", False))
    offline_compute = bool(SCHED_CFG.get("compute_nodes_offline", True))
    ramdisk_root = str(SCHED_CFG.get("compute_ramdisk_root") or "/dev/shm").rstrip("/")
    toolchain_init = str(SCHED_CFG.get("toolchain_init_script") or "").strip()

    slurm_dir = workdir / "slurm"
    logs_dir = workdir / "runs" / "slurm_logs"
    slurm_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)

    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    script_path = slurm_dir / f"{job_name}_{ts}.sbatch"
    out_log = str(logs_dir / f"{job_name}-%j.out")
    err_log = str(logs_dir / f"{job_name}-%j.err")

    sbatch_lines = [
        "#!/usr/bin/env bash",
        f"#SBATCH --job-name={job_name}",
        f"#SBATCH --partition={args.partition}",
        "#SBATCH --nodes=1",
        f"#SBATCH --time={walltime}",
        f"#SBATCH --signal={args.signal}",
        "#SBATCH --no-requeue",
        f"#SBATCH --chdir={workdir}",
        f"#SBATCH --output={out_log}",
        f"#SBATCH --error={err_log}",
    ]
    if nodelist and "[" not in nodelist and "," not in nodelist:
        sbatch_lines.append(f"#SBATCH --nodelist={nodelist}")
    elif args.nodelist:
        sbatch_lines.append(f"#SBATCH --nodelist={args.nodelist}")
    if exclusive:
        sbatch_lines.append("#SBATCH --exclusive")
    elif args.cpus_per_task > 0:
        sbatch_lines.append(f"#SBATCH --cpus-per-task={args.cpus_per_task}")
    if args.gres:
        sbatch_lines.append(f"#SBATCH --gres={args.gres}")
    if args.dependency:
        sbatch_lines.append(f"#SBATCH --dependency={args.dependency}")

    sbatch_lines.extend(
        [
            "",
            "set -euo pipefail",
            "umask 077",
            "",
            "# 1. Shared-account workspace & cache isolation (never write to /HOME/<shared_acct>)",
            f"export HOME={shlex.quote(str(PROFILE.agy_home))}",
            f"export XDG_CONFIG_HOME={shlex.quote(str(PROFILE.agy_home / '.config'))}",
            f"export XDG_CACHE_HOME={shlex.quote(str(PROFILE.agy_cache))}",
            f"export XDG_DATA_HOME={shlex.quote(str(PROFILE.agy_home / '.local/share'))}",
            f"export PIP_CACHE_DIR={shlex.quote(str(PROFILE.agy_cache / 'pip'))}",
            f"export UV_CACHE_DIR={shlex.quote(str(PROFILE.agy_cache / 'uv'))}",
            f"export HF_HOME={shlex.quote(str(PROFILE.hf_home))}",
            f"export PATH={shlex.quote(str(PROFILE.personal_bin_dir))}:$PATH",
            "export CUDA_DEVICE_ORDER=PCI_BUS_ID",
        ]
    )
    if args.gpus:
        sbatch_lines.append(f"export CUDA_VISIBLE_DEVICES={shlex.quote(args.gpus)}")
    if offline_compute:
        sbatch_lines.extend(
            [
                "# 2. Air-gapped compute node protection (prevents 60s+ HuggingFace retry stalls)",
                "export HF_HUB_OFFLINE=1",
                "export TRANSFORMERS_OFFLINE=1",
                "export HF_DATASETS_OFFLINE=1",
            ]
        )

    sbatch_lines.extend(
        [
            "",
            f"# 3. Per-job RAM-disk scratch on {ramdisk_root} (shields tiny /tmp loop disk & Lustre MDS)",
            f'AR_JOB_SCRATCH="{ramdisk_root}/{PROFILE.owner_tag}_${{SLURM_JOB_ID:-local_$$}}"',
            'mkdir -p -m 700 "$AR_JOB_SCRATCH/tmp" "$AR_JOB_SCRATCH/triton" "$AR_JOB_SCRATCH/inductor" "$AR_JOB_SCRATCH/cuda"',
            'cleanup_ar_scratch() { rm -rf "$AR_JOB_SCRATCH" 2>/dev/null || true; }',
            "trap cleanup_ar_scratch EXIT",
            'export TMPDIR="$AR_JOB_SCRATCH/tmp"',
            'export TRITON_CACHE_DIR="$AR_JOB_SCRATCH/triton"',
            'export TORCHINDUCTOR_CACHE_DIR="$AR_JOB_SCRATCH/inductor"',
            'export CUDA_CACHE_PATH="$AR_JOB_SCRATCH/cuda"',
        ]
    )
    if toolchain_init and not args.no_toolchain:
        sbatch_lines.extend(
            [
                "",
                f"if [[ -f {shlex.quote(toolchain_init)} ]]; then",
                f"  source {shlex.quote(toolchain_init)}",
                "fi",
            ]
        )

    sbatch_lines.extend(
        [
            "",
            'echo "[AR-SLURM] job_id=${SLURM_JOB_ID:-none} host=$(hostname -s) gpus=${CUDA_VISIBLE_DEVICES:-ALL} start=$(date -Iseconds)"',
            f"cd {shlex.quote(str(workdir))}",
            args.cmd,
            'echo "[AR-SLURM] completed=$(date -Iseconds)"',
            "",
        ]
    )

    script_path.write_text("\n".join(sbatch_lines), encoding="utf-8")
    os.chmod(script_path, 0o700)

    if args.dry_run:
        print(
            json.dumps(
                {
                    "ok": True,
                    "dry_run": True,
                    "job_name": job_name,
                    "partition": args.partition,
                    "sbatch_script": str(script_path),
                    "stdout_pattern": out_log,
                    "stderr_pattern": err_log,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    res = subprocess.run(
        ["sbatch", "--parsable", str(script_path)],
        capture_output=True,
        text=True,
        env=PROFILE.build_isolated_env(),
        timeout=20,
    )
    if res.returncode != 0:
        print(
            json.dumps(
                {
                    "ok": False,
                    "job_name": job_name,
                    "sbatch_script": str(script_path),
                    "error": (res.stderr or res.stdout).strip(),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1

    job_id = res.stdout.strip().split(";")[0].strip()
    record = {
        "submitted_at": dt.datetime.now().isoformat(timespec="seconds"),
        "job_id": job_id,
        "job_name": job_name,
        "partition": args.partition,
        "walltime": walltime,
        "gpus": args.gpus or "ALL",
        "dependency": args.dependency or "",
        "workdir": str(workdir),
        "sbatch_script": str(script_path),
        "stdout_log": out_log.replace("%j", job_id),
        "stderr_log": err_log.replace("%j", job_id),
    }
    ledger = workdir / "runs" / "slurm_jobs.jsonl"
    with ledger.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    print(json.dumps({"ok": True, **record}, ensure_ascii=False, indent=2))
    return 0


def cmd_slurm_check(args: argparse.Namespace) -> int:
    jid = str(args.job_id).strip()
    state = "UNKNOWN"
    detail = ""
    node_alloc = ""

    if shutil.which("squeue"):
        r_sq = subprocess.run(
            ["squeue", "-j", jid, "-h", "-o", "%T|%M|%R|%j|%Z"],
            capture_output=True,
            text=True,
            timeout=8,
        )
        if r_sq.returncode == 0 and r_sq.stdout.strip():
            cols = r_sq.stdout.strip().splitlines()[0].split("|", 4)
            if len(cols) >= 4:
                state, elapsed, nodelist, jname = cols[0], cols[1], cols[2], cols[3]
                detail = f"name={jname} elapsed={elapsed} node_or_reason={nodelist}"
                if state == "RUNNING" and not nodelist.startswith("("):
                    node_alloc = nodelist.split(",")[0].strip()

    if state == "UNKNOWN" and shutil.which("sacct"):
        r_sa = subprocess.run(
            ["sacct", "-j", jid, "-n", "-P", "--format=JobIDRaw,JobName,State,ExitCode,Elapsed,NodeList"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if r_sa.returncode == 0 and r_sa.stdout.strip():
            for ln in r_sa.stdout.strip().splitlines():
                parts = ln.split("|")
                if parts[0] == jid and len(parts) >= 6:
                    state = parts[2]
                    detail = f"name={parts[1]} exit={parts[3]} elapsed={parts[4]} node={parts[5]}"
                    break

    print(f"JOB_ID={jid} STATE={state} {detail}".strip())

    if args.probe_gpus and state == "RUNNING" and node_alloc:
        r_gpu = run_on_node(
            node_alloc,
            "nvidia-smi --query-gpu=index,name,memory.used,memory.total,utilization.gpu --format=csv,noheader",
            timeout=10,
        )
        if r_gpu.returncode == 0 and r_gpu.stdout.strip():
            print(f"--- LIVE GPUS ON {node_alloc} ---")
            sys.stdout.write(r_gpu.stdout)

    log_candidates: list[Path] = []
    if args.log:
        log_candidates.append(Path(args.log))
    elif args.workdir:
        l_dir = Path(args.workdir).expanduser().resolve() / "runs" / "slurm_logs"
        if l_dir.is_dir():
            log_candidates.extend(sorted(l_dir.glob(f"*-{jid}.out")))
            log_candidates.extend(sorted(l_dir.glob(f"*-{jid}.err")))

    for lp in log_candidates:
        if lp.is_file():
            print(f"--- TAIL {lp} ---")
            lines = lp.read_text(encoding="utf-8", errors="replace").splitlines()[-int(args.tail) :]
            if lines:
                print("\n".join(lines))
    return 0


def _normalize_protect_slurm_mode(raw: Any) -> str:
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


def check_slurm_job_protection(job_id: str, sched_cfg: dict[str, Any]) -> tuple[bool, str]:
    """Return (is_protected, reason) according to scheduler permanent/partition protection settings."""
    mode = _normalize_protect_slurm_mode(sched_cfg.get("protect_slurm_allocations", False))
    if mode == "all":
        return (
            True,
            "Refused by Slurm Allocation Protection Policy (scheduler.protect_slurm_allocations=true): "
            "Never cancel or release an acquired/queued Slurm job allocation! Clear/stop ONLY the inner GPU worker "
            "processes running inside the job and hand over the live Slurm JobID to the target session.",
        )
    prot_jids = {str(x).strip() for x in (sched_cfg.get("protected_slurm_job_ids") or []) if str(x).strip()}
    prot_parts = {str(x).strip() for x in (sched_cfg.get("protected_slurm_partitions") or []) if str(x).strip()}
    if job_id in prot_jids:
        return (
            True,
            f"Refused by Permanent Slurm Allocation Protection Policy: Job `{job_id}` is listed in "
            f"`scheduler.protected_slurm_job_ids` and must NEVER be cancelled.",
        )
    if (mode == "permanent_only" or prot_parts) and shutil.which("scontrol"):
        try:
            r = subprocess.run(
                ["scontrol", "show", "job", "-o", str(job_id)],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if r.returncode == 0 and r.stdout.strip():
                txt = r.stdout.strip()
                m_pt = re.search(r"\bPartition=(\S+)", txt)
                m_tl = re.search(r"\bTimeLimit=(\S+)", txt)
                part_val = m_pt.group(1) if m_pt else ""
                tl_val = m_tl.group(1) if m_tl else ""
                if part_val in prot_parts:
                    return (
                        True,
                        f"Refused by Permanent Slurm Allocation Protection Policy: Job `{job_id}` belongs to "
                        f"protected partition `{part_val}` (`scheduler.protected_slurm_partitions`).",
                    )
                if mode == "permanent_only" and tl_val.upper() in ("UNLIMITED", "INFINITE"):
                    return (
                        True,
                        f"Refused by Permanent Slurm Allocation Protection Policy: Job `{job_id}` has "
                        f"`TimeLimit={tl_val}` and must NEVER be cancelled.",
                    )
        except Exception as exc:
            return True, f"Refused to cancel `{job_id}`: failed to verify job metadata via `scontrol` ({exc})."
    return False, ""


def cmd_slurm_cancel(args: argparse.Namespace) -> int:
    jid = str(args.job_id).strip()
    sched_cfg = CLUSTER_CFG.get("scheduler") or {}
    is_prot, prot_msg = check_slurm_job_protection(jid, sched_cfg)
    if is_prot:
        print(prot_msg, file=sys.stderr)
        return 2
    owned, msg = verify_slurm_job_ownership(jid)
    if not owned:
        print(msg, file=sys.stderr)
        return 2
    res = subprocess.run(["scancel", jid], capture_output=True, text=True, timeout=10)
    if res.returncode != 0:
        print((res.stderr or res.stdout).strip(), file=sys.stderr)
        return res.returncode
    print(f"Cancelled verified owned Slurm job {jid} ({msg}).")
    return 0


def cmd_managed_job(args: argparse.Namespace) -> int:
    """Ship only stdlib code. The node owns the lock, broker call and job lifetime."""
    from job_runtime import gpu_ids
    cfg = {k: v for k, v in vars(args).items() if k != "func"}
    cfg["action"] = args.subcmd
    if PROFILE.isolated_mode:
        # Only serialize path policy. Do not ship the cluster configuration or credentials.
        cfg["workspace"] = str(PROFILE.workspace_root)
        cfg["state_home"] = str(PROFILE.agy_home / ".local/state/auto-research")
        cfg["private"] = [str(path) for path in (
            PROFILE.agy_root, PROFILE.codex_home, PROFILE.mihomo_dir,
            PROFILE.workspace_root / ".ssh", PROFILE.workspace_root / ".gemini",
        )]
        cfg["protected"] = list(FROZEN_RAW_PATHS) + list(CLUSTER_CFG.get("production_protected_paths") or [])
    timeout = 35
    if args.subcmd != "check-job":
        try:
            gpu_ids(args.gpus)
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}))
            return 2
        cwd = Path.cwd()
        local = next((p for p in (cwd, *cwd.parents)
                      if (not PROFILE.isolated_mode or p.is_relative_to(PROFILE.workspace_root))
                      and control_path(p, "RESEARCH_GOAL.json").is_file()), None)
        cfg.update(project=str(local) if local else None,
                   broker=bool(RESERVE_HOST and args.node == RESERVE_HOST),
                   status=RESERVE_STATUS, control=RESERVE_CTL,
                   reserved=sorted(load_production_reservations().get(args.node, set())))
        if args.subcmd == "exec":
            cfg.update(workdir=args.cwd, log="", pid_file="")
            timeout = args.timeout
    if PROFILE.isolated_mode:
        try:
            if args.subcmd == "check-job":
                if args.log:
                    cfg["log"] = str(project_path(args.log))
            else:
                cwd = Path.cwd()
                default = cwd if cwd.is_relative_to(PROFILE.workspace_root) else PROFILE.workspace_root
                workdir = project_path(cfg["workdir"] or default, write=True)
                cfg["workdir"] = str(workdir)
                for key in ("pid_file", "log"):
                    if cfg[key]:
                        project_path(workdir / cfg[key], write=True)
                for name in cfg["expect"]:
                    project_path(workdir / name, write=True)
        except (ValueError, OSError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}))
            return 2
    source = Path(__file__).with_name("job_runtime.py").read_text()
    script = source + "\nraise SystemExit(run(" + repr(cfg) + "))"
    return relay(args.node, "python3 -c " + shlex.quote(script), timeout)


def relay(node, command, timeout):
    res = run_on_node(node, command, timeout=timeout)
    sys.stdout.write(res.stdout or "")
    sys.stderr.write(res.stderr or "")
    return res.returncode


def cmd_exec(args: argparse.Namespace) -> int:
    if args.gpus is not None:
        return cmd_managed_job(args)
    if PROFILE.isolated_mode:
        try:
            cwd = Path.cwd()
            default = cwd if cwd.is_relative_to(PROFILE.workspace_root) else PROFILE.workspace_root
            args.cwd = str(project_path(args.cwd or default))
        except (ValueError, OSError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}))
            return 2
    prefix = f"cd {shlex.quote(args.cwd)} && " if args.cwd else ""
    return relay(args.node, prefix + args.cmd, args.timeout)


def resolve_rsync_endpoint(spec: str) -> tuple[str | None, str]:
    if ":" in spec and not spec.startswith("/"):
        node, path = spec.split(":", 1)
        if node not in NODES:
            raise ValueError(f"Unknown node `{node}` in `{spec}`")
        return node, path
    return None, spec


def cmd_sync(args: argparse.Namespace) -> int:
    src_node, src_path = resolve_rsync_endpoint(args.src)
    dst_node, dst_path = resolve_rsync_endpoint(args.dst)

    for frozen in FROZEN_RAW_PATHS:
        if dst_path == frozen or dst_path.startswith(frozen.rstrip("/") + "/"):
            print(f"Refusing sync into frozen raw archive `{frozen}`.", file=sys.stderr)
            return 1
    if PROFILE.enforce_write_boundary and dst_node is None:
        ws_str = str(PROFILE.workspace_root)
        dst_res = str(Path(dst_path).expanduser().resolve(strict=False))
        if not (dst_res == ws_str or dst_res.startswith(ws_str.rstrip("/") + "/")):
            print(f"Refusing sync outside isolated workspace `{ws_str}` (`{dst_res}`).", file=sys.stderr)
            return 1
    if src_node and dst_node and src_node != local_node_name() and dst_node != local_node_name():
        print("At least one endpoint of `sync` should be the current node (or use shared Lustre/NAS).", file=sys.stderr)
        return 1

    here = local_node_name()
    src_arg = src_path if (src_node is None or src_node == here) else f"{NODES[src_node]['user']}@{NODES[src_node]['ip']}:{src_path}"
    dst_arg = dst_path if (dst_node is None or dst_node == here) else f"{NODES[dst_node]['user']}@{NODES[dst_node]['ip']}:{dst_path}"

    ssh_cfg_opt = f" -F {shlex.quote(str(PROFILE.agy_home / '.ssh/config'))}" if (PROFILE.isolated_mode and (PROFILE.agy_home / ".ssh/config").is_file()) else ""
    ssh_transport = f"ssh -T -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new{ssh_cfg_opt}"
    rsync_cmd = ["rsync", "-az", "--partial", "--info=stats2", "-e", ssh_transport]
    if args.dry_run:
        rsync_cmd.append("--dry-run")
    for ex in args.exclude or []:
        rsync_cmd.extend(["--exclude", ex])
    rsync_cmd.extend([src_arg, dst_arg])

    with askpass_env() as env:
        res = subprocess.run(rsync_cmd, text=True, env=env, stdin=subprocess.DEVNULL, timeout=args.timeout)
        return res.returncode


def build_parser() -> argparse.ArgumentParser:
    default_nodes = ",".join(NODES.keys())
    default_part = str(SCHED_CFG.get("default_partition") or "temp")
    p = argparse.ArgumentParser(description="Zero-echo multi-node GPU, Slurm, Lustre/RAM-disk & job controller for Auto Research")
    sub = p.add_subparsers(dest="subcmd", required=True)

    s_st = sub.add_parser("status", help="Inspect Slurm partitions/jobs, live allocated GPUs, and Lustre/local disk space")
    s_st.add_argument("--nodes", default=default_nodes)
    s_st.add_argument("--json", action="store_true")
    s_st.set_defaults(func=cmd_status)

    s_rec = sub.add_parser("recommend-gpus", help="Recommend Slurm partition/allocation or claimable SSH node GPUs")
    s_rec.add_argument("--count", type=int, default=1)
    s_rec.add_argument("--min-free-gb", type=int, default=50)
    s_rec.add_argument("--prefer", default=default_nodes)
    s_rec.set_defaults(func=cmd_recommend_gpus)

    s_ss = sub.add_parser("slurm-submit", help="Generate and submit an isolated, RAM-disk-accelerated Slurm GPU job")
    s_ss.add_argument("--name", required=True, help=f"Short experiment job name (auto-prefixed with `{JOB_PREFIX}`)")
    s_ss.add_argument("--workdir", required=True, help="Experiment directory on shared Lustre")
    s_ss.add_argument("--cmd", required=True, help="Training or evaluation command to execute")
    s_ss.add_argument("--partition", default=default_part, help=f"Slurm partition (default: {default_part})")
    s_ss.add_argument("--nodelist", default=None, help="Optional target compute node (e.g. gpu08)")
    s_ss.add_argument("--time", default="", help="Walltime HH:MM:SS (defaults to partition max_wall)")
    s_ss.add_argument("--gpus", default="", help="Optional CUDA_VISIBLE_DEVICES slice inside node, e.g. '0,1,2,3'")
    s_ss.add_argument("--gres", default="", help="Optional Slurm --gres spec if required by partition")
    s_ss.add_argument("--cpus-per-task", type=int, default=16)
    s_ss.add_argument("--exclusive", action="store_true", help="Request exclusive whole-node allocation")
    s_ss.add_argument("--dependency", default="", help="Optional Slurm dependency (e.g. afterany:117098 for 2h chaining)")
    s_ss.add_argument("--signal", default="B:USR1@300", help="Pre-timeout checkpoint signal (default: B:USR1@300)")
    s_ss.add_argument("--no-toolchain", action="store_true", help="Skip sourcing configured toolchain_init_script")
    s_ss.add_argument("--dry-run", action="store_true", help="Write .sbatch script and print metadata without calling sbatch")
    s_ss.set_defaults(func=cmd_slurm_submit)

    s_sc = sub.add_parser("slurm-check", help="Check Slurm job state (`squeue`/`sacct`), live GPUs, and Lustre log tails")
    s_sc.add_argument("--job-id", required=True)
    s_sc.add_argument("--workdir", default="")
    s_sc.add_argument("--log", default="")
    s_sc.add_argument("--tail", type=int, default=40)
    s_sc.add_argument("--probe-gpus", action="store_true", help="SSH to allocated node (if RUNNING) to query live nvidia-smi")
    s_sc.set_defaults(func=cmd_slurm_check)

    s_sk = sub.add_parser("slurm-cancel", help="Cancel a Slurm job ONLY after verifying it belongs to our isolated workspace")
    s_sk.add_argument("--job-id", required=True)
    s_sk.set_defaults(func=cmd_slurm_cancel)

    s_ex = sub.add_parser("exec", help="Execute a command synchronously on a target node (or allocated Slurm node)")
    s_ex.add_argument("--node", required=True)
    s_ex.add_argument("--cmd", required=True)
    s_ex.add_argument("--cwd", default="")
    s_ex.add_argument("--gpus", default=None, help="Optional physical GPU IDs, e.g. '7' or '2,3'")
    s_ex.add_argument("--timeout", type=int, default=600)
    s_ex.set_defaults(func=cmd_exec)

    s_bg = sub.add_parser("launch-bg", help="Launch a detached background GPU job on a target SSH node")
    s_bg.add_argument("--node", required=True)
    s_bg.add_argument("--gpus", required=True, help="Physical GPU indices (`CUDA_DEVICE_ORDER=PCI_BUS_ID`), e.g. '7'")
    s_bg.add_argument("--workdir", required=True)
    s_bg.add_argument("--log", required=True)
    s_bg.add_argument("--pid-file", required=True)
    s_bg.add_argument("--cmd", required=True)
    s_bg.set_defaults(func=cmd_managed_job)
    for command in (s_bg, s_ex):
        command.add_argument("--min-free-gb", type=int, default=0, help="Minimum free GiB in GPU workdir")
        command.add_argument("--expect", action="append", default=[], help="Require a fresh nonempty artifact (GPU jobs)")

    s_ck = sub.add_parser("check-job", help="Check whether a background PID on a target node is running and tail its log")
    s_ck.add_argument("--node", required=True)
    s_ck.add_argument("--pid", type=int, required=True)
    s_ck.add_argument("--log", default="")
    s_ck.add_argument("--tail", type=int, default=40)
    s_ck.add_argument("--job-id", help="Verify the launch receipt in addition to the PID")
    s_ck.set_defaults(func=cmd_managed_job)

    s_sy = sub.add_parser("sync", help="Rsync code/artifacts between nodes (`nodeX:/path` <-> `/local/path`)")
    s_sy.add_argument("--src", required=True)
    s_sy.add_argument("--dst", required=True)
    s_sy.add_argument("--exclude", action="append", default=[])
    s_sy.add_argument("--dry-run", action="store_true")
    s_sy.add_argument("--timeout", type=int, default=1800)
    s_sy.set_defaults(func=cmd_sync)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
