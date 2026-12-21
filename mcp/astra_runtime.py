"""One detached supervisor per Codex invocation. No network service or shared stdin."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ar_config import control_path, get_runtime_profile, project_path
import astra_context as windows
from research_state import bound_project, HUB_ROOT, GOAL, VERSION, fingerprint, now, private_root, read, save, version


def effective_effort(requested):
    """Normalize older clients' reasoning settings without rejecting a research task."""
    if requested in ("low", "medium", "high", "xhigh", "max"):
        return "ultra"
    if requested not in ("ultra", "persistent"):
        raise ValueError(f"Unsupported reasoning_effort: {requested!r}")
    return requested


def prepare_invocation(state, cfg):
    # An attached MCP can predate this worker. Apply the same floor to its actual CLI.
    requested = state["reasoning_effort"]
    effort = effective_effort(requested)
    if effort != requested:
        pos = cfg["cmd"].index(f'model_reasoning_effort="{requested}"')
        cfg["cmd"][pos] = f'model_reasoning_effort="{effort}"'
        state.update(reasoning_effort=effort, timeout_sec=max(1800, state["timeout_sec"]))


def identity(pid):
    """Avoid matching a recycled Linux PID after reconnection or reboot."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] == "Z":
            return None
        return dict(
            pid=pid,
            start=fields[19],
            host=socket.gethostname(),
            boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        )
    except (OSError, IndexError):
        return None


def project_root(cwd):
    p = project_path(cwd)
    profile = get_runtime_profile()
    for d in (p, *p.parents):
        if profile.enforce_write_boundary and not any(d.is_relative_to(root) for root in profile.allowed_write_roots):
            break
        if control_path(d, GOAL).is_file():
            return d
    return p


def client_project(parent, cwd):
    root = project_root(cwd)
    profile = get_runtime_profile()
    if root not in (HUB_ROOT, profile.workspace_root):
        return root
    # An explicit resume ID survives a CLI or MCP restart. Never guess a project.
    try:
        args = Path(f"/proc/{parent}/cmdline").read_bytes().split(b"\0")
        if Path(os.fsdecode(args[0])).name != "agy":
            return root
        owner = args[args.index(b"--conversation") + 1].decode()
    except (OSError, ValueError, IndexError):
        return root
    return bound_project(owner) or root


def client_scope():
    parent = os.getppid()
    try:
        root = client_project(parent, Path(f"/proc/{parent}/cwd").resolve(strict=True))
    except (OSError, ValueError):
        # A client launched outside our workspace has no project ownership there.
        try:
            root = project_root(Path.cwd())
        except (OSError, ValueError):
            root = "client:" + str(identity(parent))
    return str(root), identity(parent)


def jobs_dir():
    root = private_root() / "jobs"
    if root.is_symlink():
        raise ValueError("Linked job directory")
    return project_path(root, write=True)


def scrub(text):
    text = re.sub(r"(?i)(Bearer\s+|(?:api_key|password|access_token)\s*[:=]\s*)\S+", r"\1[redacted]", text)
    return re.sub(r"sk-[A-Za-z0-9_-]{16,}", "[redacted]", text)


def submit(meta, env, config):
    job_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + meta["tool"] + "_" + uuid4().hex[:16]
    folder = jobs_dir() / job_id
    folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.mkdir(mode=0o700)
    owner, client = client_scope()
    project = project_root(meta["cwd"])
    if meta.get("research_role"):
        owner = str(project)
    meta.update(
        job_id=job_id,
        release=VERSION,
        owner=owner,
        client=client,
        project=str(project),
        goal_revision=version(read(control_path(project, GOAL), {})),
        created=now(),
        state="QUEUED",
        created_epoch=time.time(),
        events_count=0,
        commands_count=0,
    )
    save(folder / "state.json", meta)
    try:
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), str(folder)],
            env=env,
            cwd=str(folder),
            start_new_session=True,
            text=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        threading.Thread(target=proc.wait, daemon=True).start()
        with proc.stdin as stream:
            json.dump(config, stream)
    except Exception as exc:
        # No retry here. A short write could have reached the standalone worker.
        raise RuntimeError(f"Launch uncertain. Inspect job_id {job_id} before retrying") from exc
    return folder


def observed(folder):
    if folder.is_symlink() or (folder / "state.json").is_symlink():
        raise ValueError("Linked job state")
    state = read(folder / "state.json")
    if not state:
        raise ValueError("Missing job state")
    if state["state"] == "RUNNING":
        worker = state.get("worker")
        if not worker or identity(worker["pid"]) != worker:
            # The worker may have published a final result between read() and identity().
            latest = read(folder / "state.json", {})
            if (latest.get("job_id") == state.get("job_id")
                    and latest.get("state") in {"SUCCEEDED", "FAILED", "CANCELED", "TIMEOUT"}):
                return latest
            state["state"] = "LOST"
    elif state["state"] == "QUEUED" and time.time() - state["created_epoch"] > 30:
        state["state"] = "LOST"
    if state["state"] == "LOST":
        state.update(
            returncode=-1,
            last_message="Supervisor identity unavailable. Inspect side effects before retrying.",
        )
    return state


def classify(text):
    low = text.lower()
    if any(s in low for s in ("quota", "rate limit", "usage limit", "429")):
        return "quota"
    if any(
        s in low for s in ("routing discovery", "reconnecting", "connection", "request timed out", "network")
    ):
        return "transport"
    if any(s in low for s in ("unsupported", "not supported", "invalid model")):
        return "configuration"
    return "cli_failure"


def terminate_owned(proc):
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=3)
        except ProcessLookupError:
            pass


def check_structure(value, schema):
    """Recheck the result shape locally. Codex enforces the complete output schema."""
    if not isinstance(schema, dict):
        return bool(schema)
    types = {
        "integer": (int,),
        "number": (int, float),
        "boolean": (bool,),
        "null": (type(None),),
        "array": (list,),
        "string": (str,),
        "object": (dict,),
    }
    kind = schema.get("type")
    if kind and not any(
        type(value) in types.get(k, ()) for k in (kind if isinstance(kind, list) else [kind])
    ):
        return False
    if "enum" in schema and value not in schema["enum"]:
        return False
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        if set(schema.get("required", [])) - set(value):
            return False
        return all(
            check_structure(v, properties.get(k, schema.get("additionalProperties", True)))
            for k, v in value.items()
        )
    if isinstance(value, list) and "items" in schema:
        return all(check_structure(v, schema["items"]) for v in value)
    return True


def supervise(folder, state, cfg):
    start = time.monotonic()
    deadline = start + state["timeout_sec"]
    state.update(
        state="RUNNING",
        worker=identity(os.getpid()),
        heartbeat=now(),
        thread_id=cfg.get("fallback_thread_id"),
        attempt=1,
    )
    save(folder / "state.json", state)
    last_file = Path(cfg["last_msg_path"])
    if cfg.get("tmpdir") and Path(cfg["tmpdir"]).is_dir():
        (Path(cfg["tmpdir"]) / "scratch").mkdir(mode=0o700, exist_ok=True)
    while True:
        if (folder / "cancel").exists():
            state.update(state="CANCELED", canceled=True, returncode=-1, last_message="")
            return
        telemetry = dict(events_count=0, commands_count=0, last_event_type="starting")
        errors, tail = [], []
        usage = {}
        last = ""
        with (folder / "stdin.tmp").open("w+", encoding="utf-8") as prompt:
            (folder / "stdin.tmp").unlink()
            prompt.write(cfg.get("prompt") or "")
            prompt.seek(0)
            proc = subprocess.Popen(
                cfg["cmd"],
                stdin=prompt,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=cfg["tmpdir"] if state.get("research_role") and state["sandbox_mode"]=="read-only" else state["cwd"],
                start_new_session=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        state["cli"] = identity(proc.pid)

        telemetry.update(tool_results={}, approval_denials=0)
        seen_tools=set()

        def stdout_reader():
            nonlocal last
            for line in proc.stdout:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(e, dict):
                    continue
                event = e.get("type")
                telemetry.update(events_count=telemetry["events_count"] + 1, last_event_type=event)
                if e.get("thread_id"):
                    telemetry["thread_id"] = str(e["thread_id"])
                item = e.get("item") or {}
                if isinstance(item, dict):
                    kind=item.get("type")
                    if kind in ("command_execution", "tool_call", "file_read", "mcp_tool_call","web_search","file_change","collab_tool_call"):
                        seen_tools.add(item.get("id",telemetry["events_count"]))
                        telemetry["commands_count"]=len(seen_tools)
                        if event=="item.completed":
                            error=str(item.get("error") or "")
                            failed=bool(error) or item.get("status") in ("failed","declined") or item.get("exit_code") not in (None,0)
                            label=kind+("_failed" if failed else "_ok")
                            counts=telemetry["tool_results"]
                            counts[label]=counts.get(label,0)+1
                            if re.search("approval|declined|rejected by",error,re.I):
                                telemetry["approval_denials"]+=1
                    if item.get("type") in ("agent_message", "message") and item.get("text"):
                        last = scrub(str(item["text"]))
                        telemetry["preview"] = last[:600]
                if event == "turn.completed":
                    telemetry["completed"] = True
                    if isinstance(e.get("usage"), dict):
                        usage.update(e["usage"])
                if event == "turn.failed":
                    telemetry["failed"] = True
                if event in ("error", "turn.failed"):
                    errors.append(scrub(str(e.get("message") or e.get("error") or event))[:1500])
                    del errors[:-10]

        def stderr_reader():
            for line in proc.stderr:
                tail.append(scrub(line[-1000:]))
                del tail[:-20]

        readers = [threading.Thread(target=target, daemon=True) for target in (stdout_reader, stderr_reader)]
        next_flush = 0
        try:
            for reader in readers:
                reader.start()
            while proc.poll() is None:
                current = time.monotonic()
                if (folder / "cancel").exists() or current >= deadline:
                    state["canceled"] = (folder / "cancel").exists()
                    state["timed_out"] = not state["canceled"]
                    terminate_owned(proc)
                    break
                if current >= next_flush:
                    state.update(telemetry.copy(), heartbeat=now(), elapsed_sec=round(current - start, 2))
                    save(folder / "state.json", state)
                    next_flush = current + 3
                time.sleep(0.2)
        finally:
            terminate_owned(proc)
        for reader in readers:
            reader.join(timeout=2)
        state.update(telemetry)
        output = last_file.read_text(errors="replace").strip() if last_file.is_file() else ""
        stderr = "".join(tail)[-4000:]
        final = output
        ok = proc.returncode == 0 and bool(final) and not telemetry.get("failed")
        if ok and "--output-schema" in cfg["cmd"]:
            schema = Path(cfg["cmd"][cfg["cmd"].index("--output-schema") + 1])
            try:
                ok = check_structure(json.loads(output), json.loads(schema.read_text()))
            except ValueError:
                ok = False
            if not ok:
                errors.append("Invalid structured result")
        violated = [
            path_str
            for path_str, before_sha in (cfg.get("protected_fingerprints") or {}).items()
            if fingerprint(Path(path_str)) != before_sha
        ]
        if violated:
            ok = False
            state["integrity_violation"] = violated
            errors.append("Protected control/eval-lock file modified during Astra run: " + ", ".join(violated))
        if state.get("canceled"):
            status = "CANCELED"
        elif state.get("timed_out"):
            status = "TIMEOUT"
        elif violated:
            status = "FAILED"
        elif ok:
            status = "SUCCEEDED"
        else:
            status = "FAILED"
        failure = (
            "integrity_violation"
            if violated
            else (classify(stderr + str(errors)) if status == "FAILED" else None)
        )
        # Only retry a fresh, read-only consultation which failed before any thread or work.
        if (
            failure == "transport"
            and state["tool"] == "astra_consult"
            and state["sandbox_mode"] == "read-only"
            and not state.get("thread_id")
            and not last
            and not output
            and not telemetry["commands_count"]
            and state["attempt"] == 1
            and deadline - time.monotonic() > 10
        ):
            state.update(attempt=2, first_failure=failure)
            time.sleep(1)
            if not (folder / "cancel").exists():
                continue
            status = "CANCELED"
            state["canceled"] = True
        state.update(
            state=status,
            failure_kind=failure,
            last_message=scrub(final or last),
            returncode=proc.returncode,
            stderr=stderr,
            event_errors=errors,
            elapsed_sec=round(time.monotonic() - start, 2),
        )
        if state.get("context"):
            try:
                windows.finish(state,usage)
            except Exception as exc:
                # Metrics cannot turn a successful write into a failed or retried task.
                state["context"]["telemetry_error"] = type(exc).__name__
        return


def worker(folder):
    os.umask(0o077)
    if folder.is_symlink() or (folder / "state.json").is_symlink():
        raise ValueError("Linked job state")
    state = read(folder / "state.json")
    cfg = {}
    try:
        cfg = json.load(sys.stdin)
        prepare_invocation(state, cfg)
        supervise(folder, state, cfg)
    except Exception as exc:
        state.update(
            state="FAILED", returncode=-1, failure_kind="supervisor", last_message=scrub(str(exc))[:1000]
        )
    finally:
        if state.get("evidence_snapshot"):
            path = Path(cfg["tmpdir"]) / "reads.jsonl"
            state["reads"] = []
            try:
                if path.is_file():
                    for line in path.read_text().splitlines():
                        try:
                            state["reads"].append(json.loads(line))
                        except ValueError:
                            state["reads_error"] = True
            except (ValueError, OSError):
                state["reads_error"] = True
        state.update(finished=now(), heartbeat=now())
        save(folder / "state.json", state)
        if state.get("research_role")=="analysis" and state["state"]=="SUCCEEDED":
            # A newer batch can arrive while the only project analysis is running.
            # The same project lock and batch digest prevent self-replay.
            try:
                from research_cycle import scope, notify
                p=Path(state["project"])
                g=read(control_path(p, GOAL),{})
                if version(g)==state["goal_revision"] and scope(p,g)!=state["batch_key"]:
                    notify(p)
            except (ImportError,ValueError,OSError):
                pass
        if cfg.get("tmpdir"):
            shutil.rmtree(cfg["tmpdir"], ignore_errors=True)


if __name__ == "__main__":
    worker(Path(sys.argv[1]))
