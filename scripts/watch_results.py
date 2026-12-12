#!/usr/bin/env python3
"""Watch one research ledger via private tmux on shared HPC, or user systemd elsewhere."""
import argparse
import contextlib
import fcntl
import json
import os
import re
import secrets
import time
from pathlib import Path
import subprocess
import sys
from ar_config import control_path, get_runtime_profile, project_path
from research_state import GOAL, LEDGER, HUB_ROOT, atomic, digest, fingerprint, read, save, state_dir


def units(p):
    name = "auto-research-ledger-" + digest(str(p))[:16]
    executable = Path(sys.executable).resolve()
    command = HUB_ROOT / "scripts/research_cycle.py"
    if any(
        any(c.isspace() or c in "%\"'\\$" for c in str(item))
        for item in (p, executable, command)
    ):
        raise ValueError("unsupported unit path")
    return {
        name
        + ".service": f"""[Unit]
Description=Analyze new research evidence ({name})
[Service]
Type=oneshot
UMask=0077
ExecStart={executable} {command} --project-dir {p} --event
StandardOutput=null
""",
        name
        + ".path": f"""[Unit]
Description=Watch the research ledger ({name})
[Path]
PathChanged={p/LEDGER}
[Install]
WantedBy=default.target
""",
    }


def binding(project):
    goal = read(control_path(project, GOAL), {})
    owner = str(goal.get("conversation_id") or "").strip()
    if (owner and goal.get("codex_collaboration") is True and goal.get("active") is True
            and not goal.get("completed") and not goal.get("paused")):
        return digest(owner)
    return None


def watcher_path(project, name):
    folder = state_dir(project) / "watcher"
    path = project_path(folder / name, write=True)
    if path != folder / name:
        raise ValueError("Unexpected symlink in watcher state")
    return path


@contextlib.contextmanager
def locked(project, name):
    path = watcher_path(project, name)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as lock:
        flags = fcntl.LOCK_NB if name == "worker.lock" else 0
        fcntl.flock(lock, fcntl.LOCK_EX | flags)
        yield


def worker_running(project):
    try:
        path = watcher_path(project, "worker.lock")
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "r") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except FileNotFoundError:
        pass
    return False


def worker_env(profile):
    # A pre-existing tmux server can carry credentials from earlier interactive sessions.
    # Build a fresh environment for both the client and the worker launched via env -i.
    source = profile.build_isolated_env()
    keys = (
        "HOME", "USER", "LOGNAME", "PATH", "LANG", "LC_ALL", "TMPDIR", "CODEX_HOME",
        "AUTO_RESEARCH_HOME", "AUTO_RESEARCH_CLUSTER_CONFIG", "AUTO_RESEARCH_ISOLATED_ROOT",
        "AR_STATE_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
        "TMUX_TMPDIR",
    )
    env = {key: source[key] for key in keys if source.get(key)}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1")
    # Only forward local proxy URLs without embedded credentials into the tmux command.
    for key in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        if re.fullmatch(r"(?:https?|socks5h?)://(?:localhost|127[.]0[.]0[.]1|\[::1\]):[0-9]+/?",
                        source.get(key, "")):
            env[key] = source[key]
    return env


def tmux(profile, *args):
    socket = profile.tmux_socket_name
    if not socket or socket == "default" or not re.fullmatch(r"[A-Za-z0-9_-]+", socket):
        raise ValueError("A private named tmux socket is required")
    cmd = ["tmux", "-L", socket, "-f", str(HUB_ROOT / "config/tmux.conf"), *args]
    return subprocess.run(cmd, env=worker_env(profile), capture_output=True, text=True, timeout=10)


def sample(project):
    """Ignore partial writes and tolerate an atomic ledger replacement during hashing."""
    ledger = project_path(project / LEDGER)
    try:
        before = ledger.stat()
        if not before.st_size or not ledger.is_file():
            return None
        value = fingerprint(ledger)
        after = ledger.stat()
        if (before.st_ino, before.st_mtime_ns, before.st_size) == (after.st_ino, after.st_mtime_ns, after.st_size):
            return value
    except FileNotFoundError:
        pass
    return None


def run_watcher(project, profile, token):
    request = watcher_path(project, "request.json")
    event = watcher_path(project, "event.json")

    def enabled():
        return read(request, {}).get("token") == token

    with locked(project, "worker.lock"):
        spec = read(request, {})
        if spec.get("token") != token:
            return
        previous = last = spec["baseline"]
        child = None
        while enabled() and binding(project) == spec["binding"]:
            if child is not None and child.poll() is not None:
                save(event, {"digest": last, "exit_code": child.returncode})
                child = None
            current = sample(project)
            if current and current == previous and current != last and child is None:
                # Serialize the final authorization with --stop. An in-flight event owns
                # its own process group and can finish even after the watcher exits.
                with locked(project, "control.lock"):
                    if not enabled() or binding(project) != spec["binding"]:
                        return
                    last = current
                    save(event, {"digest": last, "exit_code": None})
                    child = subprocess.Popen(
                        [sys.executable, str(HUB_ROOT / "scripts/research_cycle.py"),
                         "--project-dir", str(project), "--event"],
                        env=worker_env(profile), cwd=HUB_ROOT, start_new_session=True,
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
            previous = current
            for _ in range(spec["interval"]):
                time.sleep(1)
                if not enabled():
                    return


def isolated(project, profile, options):
    name = "ar_ledger_" + digest(str(project))[:16]
    request = watcher_path(project, "request.json")

    def present():
        return tmux(profile, "has-session", "-t", "=" + name).returncode == 0

    def status(spec, running):
        return dict(backend="tmux", socket=profile.tmux_socket_name, session=name,
                    running=running, interval=spec.get("interval", options.interval))

    if not (options.install or options.stop or options.status):
        return status({}, False)
    if options.status:
        spec = read(request, {})
        return status(spec, bool(spec.get("token")) and present() and worker_running(project))
    if options.stop:
        # Cooperative revocation: never kill a session, process, or unrelated server.
        with locked(project, "control.lock"):
            spec = read(request, {})
            if spec.get("token"):
                save(request, dict(spec, token=None))
        for _ in range(20):
            if not worker_running(project):
                return status(spec, False)
            time.sleep(0.1)
        raise RuntimeError("Watcher shutdown pending. Check --status before reinstalling.")
    with locked(project, "control.lock"):
        spec = read(request, {})
        owner = binding(project)
        if not owner:
            raise ValueError("active bound project required")
        if present():
            if not spec.get("token") or spec.get("binding") != owner or not worker_running(project):
                raise ValueError("Watcher session occupied or stopping. Check --status before installing.")
            return status(spec, True)
        # Check that no other worker holds the project lock (e.g. on another login host).
        with locked(project, "worker.lock"):
            spec = dict(token=secrets.token_hex(16), binding=owner,
                        baseline=sample(project), interval=options.interval)
            save(request, spec)
        cmd = ["env", "-i", *(f"{k}={v}" for k, v in worker_env(profile).items()),
               sys.executable, str(HUB_ROOT / "scripts/watch_results.py"),
               "--project-dir", str(project), "--_watch", spec["token"]]
        result = tmux(profile, "new-session", "-d", "-s", name, "-c", str(HUB_ROOT), *cmd)
        if result.returncode:
            save(request, dict(spec, token=None))
            raise RuntimeError("Cannot start private tmux ledger watcher")
        for _ in range(40):
            if worker_running(project):
                return status(spec, True)
            time.sleep(0.1)
        save(request, dict(spec, token=None))
        raise RuntimeError("Watcher did not acquire its private project lock")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project-dir", type=Path, required=True)
    operations = ap.add_mutually_exclusive_group()
    for op in ("install", "status", "stop"):
        operations.add_argument("--" + op, action="store_true")
    operations.add_argument("--_watch", help=argparse.SUPPRESS)
    ap.add_argument("--interval", type=int, choices=range(5, 16), default=10, help="HPC sample interval in seconds")
    a = ap.parse_args(argv)
    profile = get_runtime_profile()
    p = project_path(a.project_dir, write=bool(a.install or a._watch))
    if profile.isolated_mode:
        if a._watch:
            run_watcher(p, profile, a._watch)
        else:
            print(json.dumps(isolated(p, profile, a)))
        return
    if a._watch:
        ap.error("The tmux worker requires isolated mode")
    spec = units(p)
    name = next(n for n in spec if n.endswith(".path"))
    if a.status:
        running = subprocess.run(["systemctl", "--user", "is-active", "--quiet", name]).returncode == 0
        print(json.dumps(dict(backend="systemd", unit=name, running=running)))
        return
    print(name)
    if a.stop:
        subprocess.run(["systemctl", "--user", "disable", "--now", name], check=True)
    if a.install:
        if not binding(p):
            ap.error("active bound project required")
        root = Path.home() / ".config/systemd/user"
        for n, content in spec.items():
            file = root / n
            if file.exists() and file.read_text() != content:
                raise ValueError("unit already exists with other settings")
            atomic(file, content)
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "--user", "enable", "--now", name], check=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
