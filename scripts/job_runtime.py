"""Self-contained Linux job supervisor sent via cluster_ctl to the execution node."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
from uuid import uuid4


def has_goal(folder):
    # This module also runs standalone on remote workers without the hub package.
    state = folder / "state"
    controls = state / "auto-research"
    return (folder / "RESEARCH_GOAL.json").is_file() or (
        not state.is_symlink() and not controls.is_symlink()
        and (controls / "RESEARCH_GOAL.json").is_file()
    )


def identity(pid):
    try:
        parts = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        if parts[0] != "Z":
            return [pid, parts[19], Path("/proc/sys/kernel/random/boot_id").read_text().strip()]
    except (OSError, IndexError):
        return None


def atomic(path, text):
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def gpu_ids(value):
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:,(?:0|[1-9][0-9]*))*", value or ""):
        raise ValueError("Expected comma-separated physical GPU IDs")
    ids = list(map(int, value.split(",")))
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate GPU ID")
    return ids


def scoped(cfg, path, *, internal=False, write=False):
    """Validate paths on the execution node, where symlink targets may differ."""
    if not cfg.get("workspace"):
        return path
    resolved = path.resolve()
    if not resolved.is_relative_to(Path(cfg["workspace"]).resolve()):
        raise ValueError(f"Outside isolated workspace: {path}")
    if not internal:
        blocked = list(cfg.get("private", []))
        if write:
            blocked.extend(cfg.get("protected", []))
        if any(resolved.is_relative_to(Path(base).resolve()) for base in blocked if base):
            raise ValueError(f"Protected path: {path}")
    return resolved


def legacy_member(pid, project, source, *, isolated=False):
    """Old workers may run from a shared directory. Do not log process arguments."""
    proc = Path("/proc") / str(pid)
    cwd = (proc / "cwd").resolve(strict=True)
    roots = [project] if has_goal(project) else []
    if source:
        roots.append(Path(source))
    if any(cwd.is_relative_to(root) for root in roots):
        return True
    args = (proc / "cmdline").read_bytes().split(b"\0")
    paths = [Path(os.fsdecode(arg).split("=", 1)[-1]) for arg in args if arg]
    if isolated:
        # Different users sharing a UID may use the same topic/directory name.
        return any(path.is_absolute() and path.resolve().is_relative_to(root) for root in roots for path in paths)
    return any(path.is_absolute() and root.name in path.parts for root in roots for path in paths)


def preflight(cfg, ids, project):
    if set(ids).intersection(cfg["reserved"]):
        raise ValueError("GPU reserved for production")
    if not cfg["broker"]:
        return
    path = Path(cfg["status"])
    if not path.is_file() or time.time() - path.stat().st_mtime > 30:
        raise ValueError("Missing or stale broker status")
    snapshot = json.loads(path.read_text())
    broker = snapshot["broker"]
    owned = broker["allocations"].get("auto_research", [])
    if len(set(owned).union(ids)) > broker["target_quotas"]["auto_research"]:
        raise ValueError("Insufficient auto_research quota")
    for gpu in ids:
        item = snapshot["gpus"][str(gpu)]
        if any(gpu in cards for user, cards in broker["allocations"].items() if user != "auto_research"):
            raise ValueError("Allocated to a different consumer")
        if (
            item.get("owner") not in (None, "auto_research")
            or item.get("granted_to") not in (None, "auto_research")
            or item.get("yield_to")
            or str(gpu) in broker["yield_requests"]
        ):
            raise ValueError("GPU owned by another consumer or pending yield")
        # Include jobs started before registry rollout. Never signal their PIDs.
        for pid in item["compute_pids"]:
            if pid in (item.get("idle_shield_pid"), item.get("our_worker_pid")):
                continue
            if not legacy_member(pid, project, cfg.get("project"), isolated=bool(cfg.get("workspace"))):
                raise ValueError("Unrelated active GPU process")
    result = subprocess.run(
        [cfg["control"], "prepare-use", "--consumer", "auto_research", "--gpus", cfg["gpus"], "--json"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    reply = json.loads(result.stdout.strip().splitlines()[-1] or "{}") if result.stdout.strip() else {}
    if (
        result.returncode
        or reply.get("ok") is not True
        or reply.get("consumer") != "auto_research"
        or sorted(ids) != sorted(reply.get("prepared_gpus", []))
        or not set(ids).issubset(reply.get("allocated", []))
    ):
        raise ValueError(reply.get("error") or "Broker did not confirm allocation")


def progress(row):
    path = Path(row["log"]) if row["log"] else None
    if path and path.is_file():
        info = path.stat()
        row.update(log_bytes=info.st_size, last_progress=info.st_mtime)
    return row


def inspect_job(root, cfg):
    pid = cfg["pid"]
    if pid <= 0:
        raise ValueError("Expected positive PID")
    path = root / f"{pid}.json"
    if path.is_symlink():
        raise ValueError("Invalid job receipt")
    if path.is_file():
        row = json.loads(path.read_text())
        if cfg.get("job_id") and cfg["job_id"] != row["job_id"]:
            raise ValueError("Job ID does not match PID record")
        if row["state"] == "RUNNING":
            # The supervisor reaps its child before verifying artifacts and publishing the
            # final receipt. A missing child during that interval is not a lost supervisor.
            child = identity(pid) if row["process"] else None
            if identity(row["supervisor"][0]) != row["supervisor"]:
                # An atomic rename may have completed after our original read.
                if path.is_symlink():
                    raise ValueError("Invalid job receipt")
                latest = json.loads(path.read_text())
                if latest["job_id"] != row["job_id"]:
                    raise ValueError("PID record changed during verification")
                row = latest
                if row["state"] == "RUNNING":
                    row["state"] = "LOST"
            elif time.time() - row["heartbeat"] > 45:
                row["state"] = "UNCONFIRMED"
            elif child is not None and child != row["process"]:
                row["state"] = "LOST"
            elif child is None:
                row["finalizing"] = True
        if row.get("log"):
            scoped(cfg, Path(row["log"]))
        progress(row)
    elif cfg.get("job_id"):
        raise ValueError("No matching job")
    else:
        row = dict(pid=pid, legacy=True, state="RUNNING" if identity(pid) else "STOPPED", verified=False)
    print("STATE=" + row["state"])
    print(json.dumps(row), flush=True)
    if cfg.get("log"):
        path = scoped(cfg, Path(cfg["log"]))
        subprocess.run(["tail", "-n", str(max(0, cfg["tail"])), "--", str(path)])
    return 0


def ensure_storage(directory, minimum):
    info = os.statvfs(directory)
    if (
        not os.access(directory, os.W_OK | os.X_OK)
        or info.f_bavail < 1
        or info.f_bavail * info.f_frsize < minimum * 1024**3
        or (info.f_files and info.f_favail < 1)
    ):
        raise ValueError(f"Insufficient writable space or inodes on {directory}")


def artifact(path):
    if not path.is_file():
        return None
    st = path.stat()
    return (st.st_mtime_ns, st.st_size, st.st_ino) if st.st_size else None


def launch(root, cfg, notify):
    ids = gpu_ids(cfg["gpus"])
    cwd = scoped(cfg, Path(cfg["workdir"] or ".").resolve(strict=True), write=True)
    project = next((p for p in (cwd, *cwd.parents)
                    if (not cfg.get("workspace") or p.is_relative_to(cfg["workspace"]))
                    and has_goal(p)), cwd)
    group = cfg.get("project") or str(project)
    log = (cwd / cfg["log"]).absolute() if notify else None
    pidfile = (cwd / cfg["pid_file"]).absolute() if notify else None
    outputs = [scoped(cfg, cwd / p, write=True) for p in cfg["expect"]]
    env = dict(os.environ, CUDA_DEVICE_ORDER="PCI_BUS_ID")
    if env.get("SLURM_JOB_ID") and any(k in env for k in ("CUDA_VISIBLE_DEVICES", "SLURM_JOB_GPUS", "SLURM_STEP_GPUS")):
        if env.get("CUDA_VISIBLE_DEVICES") != cfg["gpus"]:
            raise ValueError("Cannot override the Slurm GPU mapping. Use the allocation's visible devices.")
    else:
        env["CUDA_VISIBLE_DEVICES"] = cfg["gpus"]
    if cfg["min_free_gb"] < 0:
        raise ValueError("Negative disk budget")
    ensure_storage(cwd, cfg["min_free_gb"])
    for p in [log, pidfile]:
        if p:
            scoped(cfg, p, write=True)
            p.parent.mkdir(parents=True, exist_ok=True)
            ensure_storage(p.parent, 0)
            if p.is_symlink() or (p.exists() and not p.is_file()):
                raise ValueError("Expected a regular output file")
    if log and log.resolve() == pidfile.resolve():
        raise ValueError("Distinct log and PID files required")
    # The same per-node lock covers conflict checks, broker handoff and registration.
    lock_fd = os.open(root / "lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock_fd, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for path in root.glob("*.json"):
            if path.is_symlink():
                raise ValueError("Invalid job receipt")
            prior = json.loads(path.read_text())
            if prior["state"] != "RUNNING":
                continue
            if pidfile and str(pidfile) == prior.get("pid_file"):
                raise ValueError("Active PID file")
            if set(ids).intersection(prior["devices"]):
                if (
                    prior["project"] != group
                    or prior["target"] != str(project)
                    or time.time() - prior["heartbeat"] > 45
                    or identity(prior["supervisor"][0]) != prior["supervisor"]
                ):
                    raise ValueError("GPU held by another project or unconfirmed job")
        before = [artifact(p) for p in outputs]
        stream = None
        if log:
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
            stream = os.fdopen(os.open(log, flags, 0o600), "ab")
        preflight(cfg, ids, project)
        proc = subprocess.Popen(
            ["bash", "-c", cfg["cmd"]],
            cwd=cwd,
            env=env,
            stdout=stream,
            stderr=subprocess.STDOUT if stream else None,
            stdin=subprocess.DEVNULL,
        )
        row = dict(
            job_id=uuid4().hex,
            node=cfg["node"],
            pid=proc.pid,
            process=identity(proc.pid),
            supervisor=identity(os.getpid()),
            started=time.time(),
            heartbeat=time.time(),
            workdir=str(cwd),
            log=str(log) if log else "",
            pid_file=str(pidfile) if pidfile else "",
            project=group,
            target=str(project),
            devices=ids,
            gpus=cfg["gpus"],
            min_free_gb=cfg["min_free_gb"],
            cmd_sha256=hashlib.sha256(cfg["cmd"].encode()).hexdigest(),
            state="RUNNING",
        )
        path = root / f"{proc.pid}.json"
        atomic(path, json.dumps(row))
        if pidfile:
            atomic(pidfile, str(proc.pid) + "\n")
    if notify:
        try:
            with notify:
                notify.write(json.dumps(dict(row, ok=True)) + "\n")
        except BrokenPipeError:
            pass  # Keep supervising after the SSH client disconnects.
    while True:
        try:
            code = proc.wait(timeout=10)
            break
        except subprocess.TimeoutExpired:
            row["heartbeat"] = time.time()
            atomic(path, json.dumps(progress(row)))
    missing = [str(p) for p, old in zip(outputs, before) if not artifact(p) or artifact(p) == old]
    row.update(
        state="FAILED" if code else ("UNCONFIRMED" if missing else "SUCCEEDED"),
        exit_code=code,
        missing_or_unchanged=missing,
        finished=time.time(),
        heartbeat=time.time(),
    )
    atomic(path, json.dumps(progress(row)))
    return code or int(bool(missing))


def run(cfg):
    os.umask(0o077)
    notify = None
    try:
        state = Path(cfg["state_home"]) if cfg.get("workspace") else Path.home() / ".local/state/auto-research"
        root = scoped(cfg, state / "cluster" / socket.gethostname(), internal=True)
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if cfg["action"] == "check-job":
            return inspect_job(root, cfg)
        if cfg["action"] == "launch-bg":
            r, w = os.pipe()
            if os.fork():
                os.close(w)
                with os.fdopen(r) as pipe:
                    reply = json.loads(
                        pipe.readline() or '{"ok":false,"error":"Launch uncertain. Check job before retry."}'
                    )
                print(json.dumps(reply))
                return 0 if reply["ok"] else 2
            os.close(r)
            os.setsid()
            notify = os.fdopen(w, "w")
            with open(os.devnull, "r+") as null:
                for fd in (0, 1, 2):
                    os.dup2(null.fileno(), fd)
        return launch(root, cfg, notify)
    except Exception as exc:
        if not notify or not notify.closed:
            print(
                json.dumps(dict(ok=False, node=cfg["node"], error=str(exc))),
                file=notify or sys.stdout,
                flush=True,
            )
        return 2
