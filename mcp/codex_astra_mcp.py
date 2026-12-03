#!/usr/bin/env python3
"""Stdio MCP Server bridging Antigravity (Gemini 4 Carbon) to OpenAI Codex CLI (GPT-6.2-Astra).

Zero third-party dependencies (Python 3.10+ stdlib only).
Runs under Antigravity's host Language Server (`ls_core`) outside the terminal sandbox,
while enforcing strict Codex-side sandboxing (`read-only` or `workspace-write`) on every call
so Codex never inherits global `danger-full-access`.

v1.3 Architecture Upgrades:
- Paired with `"timeoutSeconds": 3600` in `mcp_config.json` to eliminate Antigravity's 3m0s default cutoff.
- Multi-threaded concurrent JSON-RPC dispatch (`ping`, `tools/list`, parallel `astra_*` calls never block).
- Effort-aware minimum timeout floors (`ultra` >= 1800s, `high/xhigh/max` >= 900s) so accidental small
  `timeout_sec` arguments from callers never `SIGTERM` Astra mid-reasoning.
- Real-time JSONL stream tracking, MCP `notifications/progress` heartbeats, optional `background=true`
  non-blocking launch, and `astra_wait` for polling/recovering in-flight or recent Astra runs losslessly.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

HUB_ROOT = Path(os.environ.get("AUTO_RESEARCH_HOME") or Path(__file__).resolve().parents[1]).resolve()
sys.path.insert(0, str(HUB_ROOT / "scripts"))
from ar_config import USER_HOME, load_cluster_config  # noqa: E402

SERVER_NAME = "auto-research-codex"
SERVER_VERSION = "1.3.0"
SUPPORTED_PROTOCOLS = {"2024-11-05", "2025-03-26", "2025-06-18"}
DEFAULT_PROTOCOL = "2024-11-05"

CALL_LOG_DIR = HUB_ROOT / "logs" / "astra_calls"
DEFAULT_CWD = USER_HOME
DEFAULT_MODEL = os.environ.get("ASTRA_MODEL", "gpt-6.2-astra")
DEFAULT_EFFORT = os.environ.get("ASTRA_REASONING_EFFORT", "ultra")
VALID_EFFORTS = ["low", "medium", "high", "xhigh", "max", "ultra"]
DEFAULT_TIMEOUT_SEC = 2400
MAX_TIMEOUT_SEC = 3600

EFFORT_MIN_TIMEOUT_SEC: dict[str, int] = {
    "low": 300,
    "medium": 600,
    "high": 900,
    "xhigh": 1200,
    "max": 1500,
    "ultra": 1800,
}

_STDOUT_LOCK = threading.Lock()
_JOBS_LOCK = threading.Lock()
_ACTIVE_REQ_LOCK = threading.Lock()
_ACTIVE_REQ_THREADS: set[threading.Thread] = set()


@dataclasses.dataclass
class AstraJob:
    job_id: str
    tool_name: str
    title: str
    model: str
    effort: str
    cwd: Path
    sandbox_label: str
    prompt: str
    extra_meta: dict[str, Any]
    timeout_sec: int
    start_mono: float
    tmpdir: Path
    last_msg_path: Path
    proc: subprocess.Popen[str]
    done_event: threading.Event = dataclasses.field(default_factory=threading.Event)
    lock: threading.Lock = dataclasses.field(default_factory=threading.Lock)
    thread_id: str | None = None
    events_count: int = 0
    commands_count: int = 0
    last_activity_mono: float = 0.0
    last_event_type: str = "starting"
    event_messages: list[str] = dataclasses.field(default_factory=list)
    event_errors: list[str] = dataclasses.field(default_factory=list)
    stderr_chunks: list[str] = dataclasses.field(default_factory=list)
    returncode: int | None = None
    timed_out: bool = False
    canceled: bool = False
    elapsed_sec: float = 0.0
    last_message: str = ""
    audit_path: str = ""
    final_markdown: str = ""
    final_is_err: bool = False


_JOBS: dict[str, AstraJob] = {}
_JOB_ORDER: list[str] = []


def send_jsonrpc(payload: dict[str, Any]) -> None:
    line = json.dumps(payload, ensure_ascii=False) + "\n"
    with _STDOUT_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def emit_progress(progress_token: Any, progress: float, total: float | None, message: str) -> None:
    if progress_token is None:
        return
    params: dict[str, Any] = {
        "progressToken": progress_token,
        "progress": round(progress, 1),
        "message": message,
    }
    if total is not None:
        params["total"] = round(total, 1)
    try:
        send_jsonrpc({"jsonrpc": "2.0", "method": "notifications/progress", "params": params})
    except Exception:
        pass


def get_runtime_settings() -> tuple[tuple[str, ...], str, int]:
    cfg, _ = load_cluster_config()
    frozen = [str(p) for p in (cfg.get("frozen_readonly_paths") or []) if p]
    protected = tuple(
        frozen
        + [
            str(USER_HOME / ".gemini"),
            str(USER_HOME / ".codex"),
            str(USER_HOME / ".ssh"),
        ]
    )
    cred_file = str(cfg.get("credential_file") or (USER_HOME / "agent.md"))
    mihomo_port = int((cfg.get("local_mihomo") or {}).get("proxy_port") or 27890)
    return protected, cred_file, mihomo_port


def find_codex_bin() -> str:
    candidates = [
        os.environ.get("CODEX_BIN", ""),
        str(USER_HOME / ".local" / "bin" / "codex"),
        str(USER_HOME / ".codex" / "packages" / "standalone" / "current" / "bin" / "codex"),
        shutil.which("codex") or "",
    ]
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    raise FileNotFoundError("Cannot locate executable `codex` binary.")


def is_forbidden_write_dir(path_str: str) -> str | None:
    protected, _, _ = get_runtime_settings()
    resolved = str(Path(path_str).expanduser().resolve())
    for prefix in protected:
        p_res = str(Path(prefix).expanduser().resolve(strict=False))
        if resolved == p_res or resolved.startswith(p_res + "/"):
            return f"Directory `{resolved}` is protected against automated writes ({prefix})."
    return None


def check_git_state(cwd: Path) -> tuple[bool, bool]:
    """Return (is_git_worktree, has_head_commit)."""
    try:
        r1 = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if r1.returncode != 0 or r1.stdout.strip() != "true":
            return False, False
        r2 = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--verify", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return True, (r2.returncode == 0)
    except Exception:
        return False, False


def redact_sensitive(text: str) -> str:
    if not text:
        return text
    text = re.sub(r"(Bearer\s+)[A-Za-z0-9._\-]{16,}", r"\1[REDACTED]", text)
    text = re.sub(r"(sk-[A-Za-z0-9_\-]{16,})", "[REDACTED_KEY]", text)
    return text


def write_audit_log(job_id: str, record: dict[str, Any]) -> str:
    try:
        CALL_LOG_DIR.mkdir(parents=True, exist_ok=True)
        out_path = CALL_LOG_DIR / f"{job_id}.json"
        out_path.write_text(
            json.dumps(record, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return str(out_path)
    except Exception as exc:
        sys.stderr.write(f"[{SERVER_NAME}] audit log warning: {exc}\n")
        return ""


def apply_smart_proxy_env(env: dict[str, str]) -> None:
    """Prefer 24/7 local Mihomo daemon whenever online so Astra survives SSH reverse-tunnel drops."""
    _, _, mihomo_port = get_runtime_settings()
    no_proxy = "127.0.0.1,localhost,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"
    env["NO_PROXY"] = no_proxy
    env["no_proxy"] = no_proxy
    try:
        with socket.create_connection(("127.0.0.1", mihomo_port), timeout=0.25):
            proxy_url = f"http://127.0.0.1:{mihomo_port}"
            for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
                env[k] = proxy_url
            return
    except OSError:
        pass


def clamp_timeout(val: Any, effort: str = "ultra") -> int:
    """Clamp wall-clock timeout while preventing accidental short timeouts on high/ultra reasoning."""
    allow_short = os.environ.get("ASTRA_ALLOW_SHORT_TIMEOUT") == "1"
    floor = 30 if allow_short else EFFORT_MIN_TIMEOUT_SEC.get(effort, 900)
    if val is None:
        return max(floor, DEFAULT_TIMEOUT_SEC)
    try:
        t = int(val)
    except (TypeError, ValueError):
        return max(floor, DEFAULT_TIMEOUT_SEC)
    return max(floor, min(MAX_TIMEOUT_SEC, t))


def clamp_wait_sec(val: Any, fallback: int) -> int:
    if val is None:
        return fallback
    try:
        w = int(val)
    except (TypeError, ValueError):
        return fallback
    return max(0, min(MAX_TIMEOUT_SEC, w))


def resolve_cwd(raw_cwd: Any) -> tuple[Path | None, str | None]:
    cwd_str = str(raw_cwd).strip() if raw_cwd else str(DEFAULT_CWD)
    p = Path(cwd_str).expanduser()
    if not p.is_absolute():
        p = (DEFAULT_CWD / p).resolve()
    else:
        p = p.resolve()
    if not p.exists() or not p.is_dir():
        return None, f"`cwd` does not exist or is not a directory: {p}"
    return p, None


def format_result_markdown(
    title: str,
    res: dict[str, Any],
    cwd: Path,
    sandbox_mode: str,
    effort: str,
    audit_path: str,
    extra_meta: dict[str, Any] | None = None,
) -> tuple[str, bool]:
    is_err = bool(res.get("timed_out") or res.get("canceled") or (res.get("returncode") not in (0, None) and not res.get("last_message")))
    if res.get("canceled"):
        status = "CANCELED"
    elif res.get("timed_out"):
        status = "TIMEOUT"
    elif res.get("returncode") == 0:
        status = "OK"
    else:
        status = f"EXIT_{res.get('returncode')}"

    header_lines = [
        f"### {title}",
        f"- **status**: `{status}` (`{res.get('elapsed_sec')}s`, effort=`{effort}`, sandbox=`{sandbox_mode}`)",
        f"- **cwd**: `{cwd}`",
    ]
    if res.get("job_id"):
        header_lines.append(f"- **job_id**: `{res['job_id']}`")
    if res.get("thread_id"):
        header_lines.append(f"- **thread_id**: `{res['thread_id']}` (pass to `astra_resume` for multi-turn follow-up)")
    if extra_meta:
        for k, v in extra_meta.items():
            if v is not None and v != "":
                header_lines.append(f"- **{k}**: `{v}`")
    if audit_path:
        header_lines.append(f"- **audit_log**: `{audit_path}`")

    body = res.get("last_message") or "(No message returned by Codex)"
    sections = ["\n".join(header_lines), "---", body]
    if res.get("event_errors"):
        sections.append("\n#### Reported Errors\n" + "\n".join(f"- {e}" for e in res["event_errors"]))
    if is_err and res.get("stderr"):
        sections.append(f"\n#### Stderr Tail\n```text\n{res['stderr']}\n```")
    return "\n\n".join(sections), is_err


def format_running_markdown(job: AstraJob) -> str:
    now_mono = time.monotonic()
    with job.lock:
        elapsed = round(now_mono - job.start_mono, 1)
        idle_sec = round(now_mono - job.last_activity_mono, 1) if job.last_activity_mono else elapsed
        ev_cnt = job.events_count
        cmd_cnt = job.commands_count
        last_ev = job.last_event_type
        tid = job.thread_id
        partial_msg = job.event_messages[-1][:600] if job.event_messages else ""

    lines = [
        f"### {job.title} (IN PROGRESS)",
        f"- **status**: `RUNNING` (`{elapsed}s` elapsed / `{job.timeout_sec}s` max, effort=`{job.effort}`, sandbox=`{job.sandbox_label}`)",
        f"- **job_id**: `{job.job_id}`",
        f"- **cwd**: `{job.cwd}`",
        f"- **live_telemetry**: `{ev_cnt}` JSONL events (`{cmd_cnt}` workspace commands/reads), last_event=`{last_ev}` (`{idle_sec}s` ago)",
    ]
    if tid:
        lines.append(f"- **thread_id**: `{tid}`")
    lines.append("---")
    lines.append(
        "GPT-6.2-Astra is actively analyzing/executing in the background (NOT stuck). "
        f"Call `astra_wait({{\"job_id\": \"{job.job_id}\", \"wait_sec\": 600}})` to await completion and retrieve the full response."
    )
    if partial_msg:
        lines.append(f"\n#### Latest Partial Progress\n{redact_sensitive(partial_msg)}")
    return "\n".join(lines)


def _terminate_proc_group(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        for _ in range(10):
            if proc.poll() is not None:
                return
            time.sleep(0.1)
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def start_codex_job(
    *,
    tool_name: str,
    title: str,
    cmd: list[str],
    prompt_stdin: str | None,
    prompt_audit: str,
    cwd: Path,
    model: str,
    effort: str,
    sandbox_label: str,
    timeout_sec: int,
    tmpdir: Path,
    last_msg_path: Path,
    extra_meta: dict[str, Any] | None = None,
    audit_extra: dict[str, Any] | None = None,
) -> AstraJob:
    start_mono = time.monotonic()
    env = os.environ.copy()
    local_bin = str(USER_HOME / ".local" / "bin")
    if local_bin not in env.get("PATH", "").split(":"):
        env["PATH"] = f"{local_bin}:{env.get('PATH', '')}"
    apply_smart_proxy_env(env)

    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        stdin=subprocess.PIPE if prompt_stdin is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        env=env,
        start_new_session=True,
    )
    if prompt_stdin is not None and proc.stdin is not None:
        try:
            proc.stdin.write(prompt_stdin)
            proc.stdin.close()
        except BrokenPipeError:
            pass

    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    short_id = uuid.uuid4().hex[:8]
    job_id = f"{ts}_{tool_name}_{short_id}"
    job = AstraJob(
        job_id=job_id,
        tool_name=tool_name,
        title=title,
        model=model,
        effort=effort,
        cwd=cwd,
        sandbox_label=sandbox_label,
        prompt=prompt_audit,
        extra_meta=dict(extra_meta or {}),
        timeout_sec=timeout_sec,
        start_mono=start_mono,
        last_activity_mono=start_mono,
        tmpdir=tmpdir,
        last_msg_path=last_msg_path,
        proc=proc,
    )

    with _JOBS_LOCK:
        _JOBS[job_id] = job
        _JOB_ORDER.append(job_id)
        # Bound in-memory completed job cache to last 64 runs
        if len(_JOB_ORDER) > 64:
            old_id = _JOB_ORDER.pop(0)
            if old_id in _JOBS and _JOBS[old_id].done_event.is_set():
                _JOBS.pop(old_id, None)

    raw_stdout_lines: list[str] = []

    def _stdout_reader() -> None:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            raw_stdout_lines.append(raw_line)
            line = raw_line.strip()
            now_m = time.monotonic()
            if not line or not line.startswith("{"):
                with job.lock:
                    job.last_activity_mono = now_m
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                continue
            etype = str(evt.get("type") or "event")
            item = evt.get("item")
            with job.lock:
                job.events_count += 1
                job.last_activity_mono = now_m
                job.last_event_type = etype
                if etype == "thread.started" and evt.get("thread_id"):
                    job.thread_id = str(evt["thread_id"])
                elif not job.thread_id and evt.get("thread_id"):
                    job.thread_id = str(evt["thread_id"])
                if isinstance(item, dict):
                    itype = str(item.get("type") or "")
                    if itype in ("command_execution", "tool_call", "file_read", "mcp_tool_call"):
                        job.commands_count += 1
                    if itype in ("agent_message", "message") and isinstance(item.get("text"), str):
                        job.event_messages.append(item["text"])
                if etype in ("error", "turn.failed"):
                    msg = evt.get("message") or (evt.get("error", {}) if isinstance(evt.get("error"), dict) else evt.get("error"))
                    if msg:
                        job.event_errors.append(str(msg))

    def _stderr_reader() -> None:
        assert proc.stderr is not None
        for raw_line in proc.stderr:
            job.stderr_chunks.append(raw_line)

    t_out = threading.Thread(target=_stdout_reader, name=f"{job_id}_out", daemon=True)
    t_err = threading.Thread(target=_stderr_reader, name=f"{job_id}_err", daemon=True)
    t_out.start()
    t_err.start()

    def _reaper() -> None:
        try:
            proc.wait(timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            job.timed_out = True
            _terminate_proc_group(proc)
            try:
                proc.wait(timeout=5)
            except Exception:
                pass

        t_out.join(timeout=3.0)
        t_err.join(timeout=3.0)

        elapsed = round(time.monotonic() - job.start_mono, 2)
        last_message = ""
        if job.last_msg_path.exists():
            try:
                last_message = job.last_msg_path.read_text(encoding="utf-8", errors="replace").strip()
            except Exception:
                last_message = ""
        if not last_message and job.event_messages:
            last_message = job.event_messages[-1].strip()
        full_stdout = "".join(raw_stdout_lines)
        if not last_message and full_stdout and not full_stdout.lstrip().startswith("{"):
            last_message = full_stdout.strip()

        stderr_tail = redact_sensitive("".join(job.stderr_chunks).strip()[-4000:])
        clean_last = redact_sensitive(last_message)
        clean_errs = [redact_sensitive(e) for e in job.event_errors]

        with job.lock:
            job.returncode = proc.returncode
            job.elapsed_sec = elapsed
            job.last_message = clean_last
            job.event_errors = clean_errs
            if not job.thread_id and audit_extra and audit_extra.get("fallback_thread_id"):
                job.thread_id = str(audit_extra["fallback_thread_id"])

        res_dict = {
            "job_id": job.job_id,
            "returncode": job.returncode,
            "timed_out": job.timed_out,
            "canceled": job.canceled,
            "elapsed_sec": job.elapsed_sec,
            "thread_id": job.thread_id,
            "events_count": job.events_count,
            "commands_count": job.commands_count,
            "last_message": job.last_message,
            "event_errors": job.event_errors,
            "stderr": stderr_tail,
        }
        audit_record = {
            "tool": job.tool_name,
            "model": job.model,
            "reasoning_effort": job.effort,
            "cwd": str(job.cwd),
            "prompt": job.prompt,
            **(audit_extra or {}),
            **res_dict,
        }
        audit_record.pop("fallback_thread_id", None)
        audit_path = write_audit_log(job.job_id, audit_record)
        md, is_err = format_result_markdown(
            job.title,
            res_dict,
            job.cwd,
            job.sandbox_label,
            job.effort,
            audit_path,
            extra_meta=job.extra_meta,
        )
        with job.lock:
            job.audit_path = audit_path
            job.final_markdown = md
            job.final_is_err = is_err

        shutil.rmtree(job.tmpdir, ignore_errors=True)
        job.done_event.set()

    threading.Thread(target=_reaper, name=f"{job_id}_reap", daemon=True).start()
    return job


def await_job_with_progress(
    job: AstraJob,
    wait_sec: int,
    progress_token: Any = None,
) -> tuple[str, bool]:
    if wait_sec <= 0:
        return format_running_markdown(job), False

    deadline = time.monotonic() + wait_sec
    while True:
        rem = deadline - time.monotonic()
        if rem <= 0:
            break
        step = min(15.0, rem)
        if job.done_event.wait(timeout=step):
            with job.lock:
                return job.final_markdown, job.final_is_err
        with job.lock:
            elapsed = time.monotonic() - job.start_mono
            ev_cnt = job.events_count
            cmd_cnt = job.commands_count
            last_ev = job.last_event_type
        emit_progress(
            progress_token,
            elapsed,
            float(job.timeout_sec),
            f"[{job.tool_name}/{job.effort}] active {int(elapsed)}s ({ev_cnt} events, {cmd_cnt} reads/cmds, last={last_ev})",
        )

    if job.done_event.is_set():
        with job.lock:
            return job.final_markdown, job.final_is_err
    return format_running_markdown(job), False


def handle_astra_consult(args: dict[str, Any], progress_token: Any = None) -> tuple[str, bool]:
    prompt = str(args.get("prompt", "")).strip()
    if not prompt:
        return "Missing required `prompt`.", True
    cwd, err = resolve_cwd(args.get("cwd"))
    if err or cwd is None:
        return err or "Invalid cwd", True

    _, cred_file, _ = get_runtime_settings()
    model = str(args.get("model") or DEFAULT_MODEL).strip()
    effort = str(args.get("reasoning_effort") or DEFAULT_EFFORT).strip()
    timeout_sec = clamp_timeout(args.get("timeout_sec"), effort)
    background = bool(args.get("background", False))
    wait_sec = 0 if background else clamp_wait_sec(args.get("wait_sec"), timeout_sec)
    output_schema = args.get("output_schema")

    safety_preamble = (
        "[Auto-Research Collaboration Policy]\n"
        "You are operating in READ-ONLY consultation mode alongside Gemini 4 Carbon on a multi-node Linux GPU cluster. "
        f"Do NOT attempt to read `{cred_file}` or echo credentials. "
        "Base all claims on actual files/logs inspected in the workspace.\n\n"
    )
    full_prompt = safety_preamble + prompt
    codex_bin = find_codex_bin()

    tmp = Path(tempfile.mkdtemp(prefix="astra_consult_"))
    last_msg = tmp / "last_message.md"
    cmd = [
        codex_bin,
        "exec",
        "-m",
        model,
        "-c",
        f'model_reasoning_effort="{effort}"',
        "-c",
        'approval_policy="never"',
        "-s",
        "read-only",
        "--skip-git-repo-check",
        "-C",
        str(cwd),
        "--json",
        "-o",
        str(last_msg),
    ]
    if output_schema:
        schema_file = tmp / "schema.json"
        schema_str = json.dumps(output_schema) if isinstance(output_schema, dict) else str(output_schema)
        schema_file.write_text(schema_str, encoding="utf-8")
        cmd.extend(["--output-schema", str(schema_file)])
    cmd.append("-")

    job = start_codex_job(
        tool_name="astra_consult",
        title="Astra Read-Only Consultation",
        cmd=cmd,
        prompt_stdin=full_prompt,
        prompt_audit=prompt,
        cwd=cwd,
        model=model,
        effort=effort,
        sandbox_label="read-only",
        timeout_sec=timeout_sec,
        tmpdir=tmp,
        last_msg_path=last_msg,
    )
    return await_job_with_progress(job, wait_sec, progress_token)


def handle_astra_code(args: dict[str, Any], progress_token: Any = None) -> tuple[str, bool]:
    prompt = str(args.get("prompt", "")).strip()
    if not prompt:
        return "Missing required `prompt`.", True
    cwd, err = resolve_cwd(args.get("cwd"))
    if err or cwd is None:
        return err or "Invalid cwd", True

    forbid = is_forbidden_write_dir(str(cwd))
    if forbid:
        return forbid, True

    use_worktree = bool(args.get("use_worktree", True))
    enable_network = bool(args.get("enable_network", True))
    is_git, has_head = check_git_state(cwd)
    if use_worktree and (not is_git or not has_head):
        return (
            f"`use_worktree=true` requires `{cwd}` to be a Git repository with at least one commit "
            f"(detected is_git={is_git}, has_head={has_head}). "
            f"Initialize the project with `{HUB_ROOT}/scripts/init_experiment.sh` "
            f"(or `git init && git commit`), or pass `use_worktree=false` to write directly inside `{cwd}`.",
            True,
        )

    add_dirs_raw = args.get("add_dirs") or []
    add_dirs: list[str] = []
    for d in add_dirs_raw:
        dp = str(Path(str(d)).expanduser().resolve())
        forbid_d = is_forbidden_write_dir(dp)
        if forbid_d:
            return forbid_d, True
        add_dirs.append(dp)

    _, cred_file, _ = get_runtime_settings()
    model = str(args.get("model") or DEFAULT_MODEL).strip()
    effort = str(args.get("reasoning_effort") or DEFAULT_EFFORT).strip()
    timeout_sec = clamp_timeout(args.get("timeout_sec"), effort)
    background = bool(args.get("background", False))
    wait_sec = 0 if background else clamp_wait_sec(args.get("wait_sec"), timeout_sec)

    safety_preamble = (
        "[Auto-Research Coding Policy]\n"
        "Implement the requested changes cleanly, run relevant unit/smoke tests to verify, "
        f"do NOT delete raw datasets or read `{cred_file}`, "
        "and end your response with: (1) files changed, (2) verification commands & results, "
        "(3) if running in a worktree, print `pwd` and `git branch --show-current` so the orchestrator can merge.\n\n"
    )
    full_prompt = safety_preamble + prompt
    codex_bin = find_codex_bin()

    tmp = Path(tempfile.mkdtemp(prefix="astra_code_"))
    last_msg = tmp / "last_message.md"
    cmd = [
        codex_bin,
        "exec",
        "-m",
        model,
        "-c",
        f'model_reasoning_effort="{effort}"',
        "-c",
        'approval_policy="never"',
        "-c",
        f"sandbox_workspace_write.network_access={'true' if enable_network else 'false'}",
        "-s",
        "workspace-write",
        "-C",
        str(cwd),
        "--json",
        "-o",
        str(last_msg),
    ]
    if use_worktree:
        cmd.append("--worktree")
    elif not is_git:
        cmd.append("--skip-git-repo-check")
    for d in add_dirs:
        cmd.extend(["--add-dir", d])
    cmd.append("-")

    sandbox_label = "workspace-write+worktree" if use_worktree else "workspace-write"
    job = start_codex_job(
        tool_name="astra_code",
        title="Astra Code Implementation",
        cmd=cmd,
        prompt_stdin=full_prompt,
        prompt_audit=prompt,
        cwd=cwd,
        model=model,
        effort=effort,
        sandbox_label=sandbox_label,
        timeout_sec=timeout_sec,
        tmpdir=tmp,
        last_msg_path=last_msg,
        extra_meta={"use_worktree": use_worktree, "network": enable_network},
        audit_extra={"use_worktree": use_worktree, "enable_network": enable_network, "add_dirs": add_dirs},
    )
    return await_job_with_progress(job, wait_sec, progress_token)


def handle_astra_resume(args: dict[str, Any], progress_token: Any = None) -> tuple[str, bool]:
    thread_id = str(args.get("thread_id", "")).strip()
    prompt = str(args.get("prompt", "")).strip()
    if not thread_id or not prompt:
        return "Both `thread_id` and `prompt` are required.", True
    cwd, err = resolve_cwd(args.get("cwd"))
    if err or cwd is None:
        return err or "Invalid cwd", True

    writable = bool(args.get("writable", False))
    sandbox_mode = "workspace-write" if writable else "read-only"
    if writable:
        forbid = is_forbidden_write_dir(str(cwd))
        if forbid:
            return forbid, True

    model = str(args.get("model") or DEFAULT_MODEL).strip()
    effort = str(args.get("reasoning_effort") or DEFAULT_EFFORT).strip()
    timeout_sec = clamp_timeout(args.get("timeout_sec"), effort)
    background = bool(args.get("background", False))
    wait_sec = 0 if background else clamp_wait_sec(args.get("wait_sec"), timeout_sec)
    codex_bin = find_codex_bin()

    tmp = Path(tempfile.mkdtemp(prefix="astra_resume_"))
    last_msg = tmp / "last_message.md"
    cmd = [
        codex_bin,
        "exec",
        "resume",
        "-m",
        model,
        "-c",
        f'model_reasoning_effort="{effort}"',
        "-c",
        'approval_policy="never"',
        "-c",
        f'sandbox_mode="{sandbox_mode}"',
        "--skip-git-repo-check",
        "--json",
        "-o",
        str(last_msg),
        thread_id,
        "-",
    ]
    job = start_codex_job(
        tool_name="astra_resume",
        title="Astra Multi-Turn Follow-Up",
        cmd=cmd,
        prompt_stdin=prompt,
        prompt_audit=prompt,
        cwd=cwd,
        model=model,
        effort=effort,
        sandbox_label=sandbox_mode,
        timeout_sec=timeout_sec,
        tmpdir=tmp,
        last_msg_path=last_msg,
        audit_extra={"sandbox_mode": sandbox_mode, "fallback_thread_id": thread_id},
    )
    return await_job_with_progress(job, wait_sec, progress_token)


def handle_astra_review(args: dict[str, Any], progress_token: Any = None) -> tuple[str, bool]:
    cwd, err = resolve_cwd(args.get("cwd"))
    if err or cwd is None:
        return err or "Invalid cwd", True

    base_branch = str(args.get("base_branch") or "").strip()
    commit_sha = str(args.get("commit_sha") or "").strip()
    focus_prompt = str(args.get("focus_prompt") or "").strip()
    model = str(args.get("model") or DEFAULT_MODEL).strip()
    effort = str(args.get("reasoning_effort") or DEFAULT_EFFORT).strip()
    timeout_sec = clamp_timeout(args.get("timeout_sec"), effort)
    background = bool(args.get("background", False))
    wait_sec = 0 if background else clamp_wait_sec(args.get("wait_sec"), timeout_sec)

    is_git, _ = check_git_state(cwd)
    codex_bin = find_codex_bin()

    if is_git and not focus_prompt and not background:
        tmp = Path(tempfile.mkdtemp(prefix="astra_review_"))
        last_msg = tmp / "last_message.md"
        cmd = [
            codex_bin,
            "exec",
            "review",
            "-m",
            model,
            "-c",
            f'model_reasoning_effort="{effort}"',
            "-c",
            'approval_policy="never"',
            "-c",
            'sandbox_mode="read-only"',
            "--json",
            "-o",
            str(last_msg),
        ]
        if commit_sha:
            cmd.extend(["--commit", commit_sha])
        elif base_branch:
            cmd.extend(["--base", base_branch])
        else:
            cmd.append("--uncommitted")

        job = start_codex_job(
            tool_name="astra_review",
            title="Astra Pre-Flight Code Review",
            cmd=cmd,
            prompt_stdin=None,
            prompt_audit=f"native_exec_review (base={base_branch}, commit={commit_sha})",
            cwd=cwd,
            model=model,
            effort=effort,
            sandbox_label="read-only",
            timeout_sec=timeout_sec,
            tmpdir=tmp,
            last_msg_path=last_msg,
            audit_extra={"mode": "native_exec_review"},
        )
        out_md, is_err = await_job_with_progress(job, wait_sec, progress_token)
        if not job.done_event.is_set() or (job.returncode == 0 and job.last_message):
            return out_md, is_err

    scope_desc = (
        f"commit `{commit_sha}` (`git show {commit_sha}`)"
        if commit_sha and is_git
        else f"diff against `{base_branch}` (`git diff {base_branch}...HEAD` and uncommitted changes)"
        if base_branch and is_git
        else "uncommitted changes (`git status` and `git diff HEAD`) plus untracked experiment scripts"
        if is_git
        else f"all experiment code and scripts inside `{cwd}`"
    )
    review_prompt = (
        f"Perform a rigorous, independent pre-flight code & experiment review of {scope_desc}.\n"
        "Specifically check for:\n"
        "1. Train/val/test data leakage, speaker/utterance overlap, or label/metric calculation bugs;\n"
        "2. Silent broadcasting/shape bugs, NaN/Inf numerical instabilities, gradient accumulation or DDP sync bugs;\n"
        "3. File path hazards (overwriting checkpoints, touching frozen raw data, missing seeds/reproducibility, cross-node path mismatches);\n"
        "4. Resource/GPU bounds compliance (`CUDA_DEVICE_ORDER=PCI_BUS_ID`, `CUDA_VISIBLE_DEVICES`).\n"
    )
    if focus_prompt:
        review_prompt += f"\nAdditional review focus:\n{focus_prompt}\n"
    review_prompt += "\nClassify findings into `[BLOCKER]`, `[MAJOR]`, `[MINOR]`, or state `NO_BLOCKERS` with evidence."

    return handle_astra_consult(
        {
            "prompt": review_prompt,
            "cwd": str(cwd),
            "model": model,
            "reasoning_effort": effort,
            "timeout_sec": timeout_sec,
            "background": background,
            "wait_sec": args.get("wait_sec"),
        },
        progress_token=progress_token,
    )


def _recover_latest_audit_markdown() -> tuple[str, bool]:
    if not CALL_LOG_DIR.is_dir():
        return "No active Astra jobs in memory and no historical logs found in `logs/astra_calls`.", True
    files = sorted(CALL_LOG_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        return "No active Astra jobs in memory and no historical logs found in `logs/astra_calls`.", True
    latest = files[0]
    try:
        rec = json.loads(latest.read_text(encoding="utf-8", errors="replace"))
    except Exception as exc:
        return f"Failed to read latest audit log `{latest}`: {exc}", True
    cwd = Path(str(rec.get("cwd") or DEFAULT_CWD))
    effort = str(rec.get("reasoning_effort") or DEFAULT_EFFORT)
    sandbox = str(rec.get("sandbox_mode") or ("workspace-write" if rec.get("tool") == "astra_code" else "read-only"))
    return format_result_markdown(
        f"Recovered Astra Result ({rec.get('tool', 'astra')})",
        rec,
        cwd,
        sandbox,
        effort,
        str(latest),
    )


def handle_astra_wait(args: dict[str, Any], progress_token: Any = None) -> tuple[str, bool]:
    target_id = str(args.get("job_id") or "latest").strip()
    wait_sec = clamp_wait_sec(args.get("wait_sec"), 600)
    cancel = bool(args.get("cancel", False))

    job: AstraJob | None = None
    with _JOBS_LOCK:
        if target_id == "latest":
            if _JOB_ORDER:
                # Prefer most recent still-running job if any, otherwise most recent overall
                running_ids = [jid for jid in reversed(_JOB_ORDER) if jid in _JOBS and not _JOBS[jid].done_event.is_set()]
                chosen = running_ids[0] if running_ids else _JOB_ORDER[-1]
                job = _JOBS.get(chosen)
        else:
            job = _JOBS.get(target_id)

    if job is None:
        if target_id == "latest":
            return _recover_latest_audit_markdown()
        disk_log = CALL_LOG_DIR / f"{target_id}.json"
        if disk_log.is_file():
            rec = json.loads(disk_log.read_text(encoding="utf-8", errors="replace"))
            return format_result_markdown(
                f"Recovered Astra Result ({rec.get('tool', 'astra')})",
                rec,
                Path(str(rec.get("cwd") or DEFAULT_CWD)),
                str(rec.get("sandbox_mode") or "read-only"),
                str(rec.get("reasoning_effort") or DEFAULT_EFFORT),
                str(disk_log),
            )
        return f"Unknown `job_id`: `{target_id}`. Pass `job_id=\"latest\"` to inspect the latest Astra job/log.", True

    if cancel and not job.done_event.is_set():
        job.canceled = True
        _terminate_proc_group(job.proc)
        job.done_event.wait(timeout=5.0)

    if job.done_event.is_set():
        with job.lock:
            return job.final_markdown, job.final_is_err

    return await_job_with_progress(job, wait_sec, progress_token)


TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "astra_consult",
        "description": (
            "Consult GPT-6.2-Astra (default effort=`ultra` with automatic task delegation, in strict READ-ONLY sandbox) "
            "for research hypothesis critique, root-cause debugging, math/algorithm verification, or architecture advice. "
            "Supports long-running deep reasoning (up to 60 min) as well as non-blocking `background=true` launch paired with `astra_wait`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "Clear problem statement, file/log paths to inspect, and specific questions for Astra.",
                },
                "cwd": {
                    "type": "string",
                    "description": "Absolute path to the experiment directory for Astra to inspect.",
                },
                "reasoning_effort": {
                    "type": "string",
                    "enum": VALID_EFFORTS,
                    "description": "Reasoning effort for Astra (default: ultra; use high for faster ~1-2 min tactical checks).",
                },
                "output_schema": {
                    "type": "object",
                    "description": "Optional JSON Schema object if you want Astra's final message to be strict JSON.",
                },
                "background": {
                    "type": "boolean",
                    "description": "If true, launch Astra in background and immediately return a `job_id` to poll via `astra_wait` (default: false).",
                },
                "wait_sec": {
                    "type": "integer",
                    "description": "Optional max seconds to wait in this call before returning a running `job_id` (leave unset to wait until completion).",
                },
                "timeout_sec": {
                    "type": "integer",
                    "description": "Hard wall-clock cap in seconds (default: 2400 = 40 min, max: 3600; leave unset for normal calls).",
                },
            },
            "required": ["prompt", "cwd"],
        },
    },
    {
        "name": "astra_code",
        "description": (
            "Delegate complex algorithm/module implementation and unit testing to GPT-6.2-Astra (default effort=`ultra`, "
            "`workspace-write` sandbox with network enabled). Defaults to `use_worktree=true` so Astra edits an isolated "
            "Git worktree without colliding with your main working tree."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "Detailed implementation spec, target files, constraints, and test commands to run.",
                },
                "cwd": {
                    "type": "string",
                    "description": "Absolute path to the experiment Git repository (or folder if use_worktree=false).",
                },
                "use_worktree": {
                    "type": "boolean",
                    "description": "Run Astra inside an isolated Git worktree (default: true; requires a Git repo with >=1 commit).",
                },
                "enable_network": {
                    "type": "boolean",
                    "description": "Allow network access inside Astra's workspace-write sandbox (default: true).",
                },
                "add_dirs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional extra directories that Astra is permitted to write to.",
                },
                "reasoning_effort": {
                    "type": "string",
                    "enum": VALID_EFFORTS,
                    "description": "Reasoning effort for Astra (default: ultra).",
                },
                "background": {
                    "type": "boolean",
                    "description": "If true, launch Astra coding in background and return `job_id` for `astra_wait` (default: false).",
                },
                "wait_sec": {
                    "type": "integer",
                    "description": "Optional max seconds to wait in this call before returning a running `job_id`.",
                },
                "timeout_sec": {
                    "type": "integer",
                    "description": "Hard wall-clock cap in seconds (default: 2400 = 40 min, max: 3600; leave unset for normal calls).",
                },
            },
            "required": ["prompt", "cwd"],
        },
    },
    {
        "name": "astra_resume",
        "description": (
            "Continue a multi-turn technical debate, debugging session, or iterative refinement with GPT-6.2-Astra "
            "(default effort=`ultra`) using the `thread_id` returned by an earlier Astra tool call."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "thread_id": {
                    "type": "string",
                    "description": "UUID thread_id from a previous Astra tool call.",
                },
                "prompt": {
                    "type": "string",
                    "description": "Follow-up findings, experiment logs, counter-arguments, or next instructions.",
                },
                "cwd": {
                    "type": "string",
                    "description": "Absolute path to the experiment directory.",
                },
                "writable": {
                    "type": "boolean",
                    "description": "False (default) keeps Astra in read-only sandbox; True enables workspace-write.",
                },
                "reasoning_effort": {
                    "type": "string",
                    "enum": VALID_EFFORTS,
                    "description": "Reasoning effort for Astra (default: ultra).",
                },
                "background": {
                    "type": "boolean",
                    "description": "If true, launch in background and return `job_id` for `astra_wait` (default: false).",
                },
                "wait_sec": {
                    "type": "integer",
                    "description": "Optional max seconds to wait in this call before returning a running `job_id`.",
                },
                "timeout_sec": {
                    "type": "integer",
                    "description": "Hard wall-clock cap in seconds (default: 2400 = 40 min, max: 3600; leave unset for normal calls).",
                },
            },
            "required": ["thread_id", "prompt", "cwd"],
        },
    },
    {
        "name": "astra_review",
        "description": (
            "Run an independent pre-flight Code & Experiment Review by GPT-6.2-Astra (default effort=`ultra`) "
            "before launching long/cross-node GPU training or finalizing results."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "cwd": {
                    "type": "string",
                    "description": "Absolute path to the experiment repository/directory to review.",
                },
                "base_branch": {
                    "type": "string",
                    "description": "Optional Git base branch to diff against (defaults to uncommitted changes).",
                },
                "commit_sha": {
                    "type": "string",
                    "description": "Optional specific Git commit SHA to review.",
                },
                "focus_prompt": {
                    "type": "string",
                    "description": "Optional custom review focus or domain-specific invariants to verify.",
                },
                "reasoning_effort": {
                    "type": "string",
                    "enum": VALID_EFFORTS,
                    "description": "Reasoning effort for Astra (default: ultra).",
                },
                "background": {
                    "type": "boolean",
                    "description": "If true, launch review in background and return `job_id` for `astra_wait` (default: false).",
                },
                "wait_sec": {
                    "type": "integer",
                    "description": "Optional max seconds to wait in this call before returning a running `job_id`.",
                },
                "timeout_sec": {
                    "type": "integer",
                    "description": "Hard wall-clock cap in seconds (default: 2400 = 40 min, max: 3600; leave unset for normal calls).",
                },
            },
            "required": ["cwd"],
        },
    },
    {
        "name": "astra_wait",
        "description": (
            "Wait for, inspect live JSONL progress of, or recover the result of an in-flight or recently completed "
            "Astra job (`job_id` or `\"latest\"`). Never loses completed Astra Ultra work even if an earlier call detached."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {
                    "type": "string",
                    "description": "Job ID returned by a background/detached Astra call, or `\"latest\"` (default).",
                },
                "wait_sec": {
                    "type": "integer",
                    "description": "Max seconds to wait for completion before returning a live telemetry snapshot (default: 600).",
                },
                "cancel": {
                    "type": "boolean",
                    "description": "Set true only if you explicitly want to terminate a running Astra job.",
                },
            },
        },
    },
]

TOOL_HANDLERS = {
    "astra_consult": handle_astra_consult,
    "astra_code": handle_astra_code,
    "astra_resume": handle_astra_resume,
    "astra_review": handle_astra_review,
    "astra_wait": handle_astra_wait,
}


def read_jsonrpc_message() -> dict[str, Any] | None:
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith(b"content-length:"):
            length = int(stripped.split(b":", 1)[1].strip())
            while True:
                hdr = sys.stdin.buffer.readline()
                if not hdr or hdr.strip() == b"":
                    break
            body = sys.stdin.buffer.read(length)
            if not body:
                return None
            return json.loads(body.decode("utf-8"))
        return json.loads(stripped.decode("utf-8"))


def _execute_tool_call(req_id: Any, tool_name: str, tool_args: dict[str, Any], progress_token: Any) -> None:
    cur = threading.current_thread()
    try:
        handler = TOOL_HANDLERS.get(tool_name)
        if not handler:
            send_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
                }
            )
            return
        text_out, is_err = handler(tool_args, progress_token=progress_token)
        send_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": text_out}],
                    "isError": is_err,
                },
            }
        )
    except Exception as exc:
        send_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Internal error in `{tool_name}`: {exc}"}],
                    "isError": True,
                },
            }
        )
    finally:
        with _ACTIVE_REQ_LOCK:
            _ACTIVE_REQ_THREADS.discard(cur)


def handle_request(msg: dict[str, Any]) -> None:
    method = msg.get("method", "")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    if req_id is None:
        return

    if method == "initialize":
        client_proto = str(params.get("protocolVersion") or DEFAULT_PROTOCOL)
        negotiated = client_proto if client_proto in SUPPORTED_PROTOCOLS else DEFAULT_PROTOCOL
        send_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                },
            }
        )
        return

    if method == "ping":
        send_jsonrpc({"jsonrpc": "2.0", "id": req_id, "result": {}})
        return

    if method == "tools/list":
        send_jsonrpc({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SCHEMA}})
        return

    if method == "resources/list":
        send_jsonrpc({"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}})
        return

    if method == "prompts/list":
        send_jsonrpc({"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}})
        return

    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        tool_args = params.get("arguments") or {}
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        progress_token = meta.get("progressToken") if meta else None
        worker = threading.Thread(
            target=_execute_tool_call,
            args=(req_id, tool_name, tool_args, progress_token),
            name=f"rpc_{tool_name}_{req_id}",
            daemon=True,
        )
        with _ACTIVE_REQ_LOCK:
            _ACTIVE_REQ_THREADS.add(worker)
        worker.start()
        return

    send_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }
    )


def main() -> int:
    while True:
        try:
            msg = read_jsonrpc_message()
            if msg is None:
                break
            handle_request(msg)
        except KeyboardInterrupt:
            break
        except Exception as exc:
            sys.stderr.write(f"[{SERVER_NAME}] protocol loop error: {exc}\n")
            sys.stderr.flush()

    # Wait briefly for any synchronous fast RPC handlers before stdin-EOF exit
    while True:
        with _ACTIVE_REQ_LOCK:
            pending = list(_ACTIVE_REQ_THREADS)
        if not pending:
            break
        for t in pending:
            t.join(timeout=5.0)
        break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
