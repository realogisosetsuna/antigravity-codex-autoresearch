"""Versioned research evidence, read-only comparisons and private handoff state."""

from __future__ import annotations

import collections
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path

from ar_config import control_path, HUB_ROOT, get_runtime_profile, project_path

VERSION = "3.8.2"
GOAL = "RESEARCH_GOAL.json"
LEDGER = "EXPERIMENTS.tsv"
LOCK = "EVAL_PROTOCOL.lock.json"
AUDIT = "runs/integrity_audit_report.json"
ALIGN = "runs/method_code_alignment.json"


def read(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def atomic(path, text):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".write-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        dir_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        Path(tmp).unlink(missing_ok=True)


def save(path, data):
    atomic(path, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


@contextlib.contextmanager
def exclusive(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        yield


def digest(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def fingerprint(path):
    path = project_path(path)
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 128), b""):
            h.update(chunk)
    return h.hexdigest()


def private_root():
    # A login shell, an agy plugin and a detached worker may all have different HOMEs.
    profile = get_runtime_profile()
    home = profile.workspace_root if profile.isolated_mode else Path.home()
    base = Path(os.environ.get("AR_STATE_HOME") or home / ".local/state/auto-research")
    return project_path(base / digest(str(HUB_ROOT))[:16], write=True)


def state_dir(project):
    return project_path(private_root() / "projects" / digest(str(project_path(project)))[:20], write=True)


def bound_project(conversation_id):
    """Resolve only a previously registered owner, without scanning other studies."""
    if not conversation_id:
        return None
    path = project_path(private_root() / "bindings" / (digest(conversation_id) + ".json"))
    item = read(path, {})
    if not item:
        return None
    project = project_path(item["project"])
    goal = read(control_path(project, GOAL), {})
    if goal.get("active") and goal.get("conversation_id") == conversation_id:
        return project
    return None


def bind_project(project, conversation_id):
    project = project_path(project)
    goal = read(control_path(project, GOAL), {})
    if not conversation_id or goal.get("conversation_id") != conversation_id or not goal.get("active"):
        raise ValueError("Only an active, matching conversation may be registered")
    root = project_path(private_root() / "bindings", write=True)
    with exclusive(root / ".lock"):
        if bound_project(conversation_id) not in (None, project):
            raise ValueError("Conversation already controls another project")
        save(root / (digest(conversation_id) + ".json"), {"project": str(project)})


def mode(project, goal=None):
    # There is one live policy. Old local overrides cannot bypass it.
    return "enforce"


def version(goal):
    # Completion bookkeeping must not invalidate its own signature.
    ignored = {
        "active",
        "completed",
        "completed_at",
        "conversation_id",
        "research_mode",
        "astra_sac_signoff_job_id",
        "manuscript_sha256",
        "session_generation",
        "generation_started_at",
        "generation_started_epoch",
        "pending_handoff",
        "handoff_history",
        "standing_directives",
        "handoff_policy",
        "auto_handoff_mb",
        "auto_handoff",
        "unattended_goal_mode",
    }
    return digest({k: v for k, v in goal.items() if k not in ignored})


def evidence(project, manuscripts=None):
    """Content binding for the goal, raw ledger, protocol, manuscripts and mapped sources."""
    from integrity_audit import discover_manuscripts
    goal = read(control_path(project, GOAL), {})
    files = {project / name for name in (LEDGER, LOCK, ALIGN, "RESEARCH_PLAN.md")}
    files.update(discover_manuscripts(project, manuscripts))
    for pattern in ("*.bib", "paper/**/*.bib", "docs/**/*.bib"):
        files.update(project.glob(pattern))
    files.update(project / x["file"] for x in read(project_path(project / ALIGN), {}).get("mappings", [])
                 if x.get("file"))
    files.update(project / name for name in goal.get("evidence_files", []))
    files.update(
        project / spec["file"] for spec in goal.get("reproduction_metrics", [])
    )
    # Only the lock metadata is read here. Never enumerate data/checkpoints/vaults.
    return {
        "goal": version(goal),
        "files": {
            os.path.relpath(f, project): fingerprint(f)
            for f in sorted(files)
            if f != project / AUDIT
        },
    }


def hypothesis_ids(project):
    tree = read(control_path(project, "HYPOTHESIS_TREE.json"), {})
    hypotheses = {
        i["id"] for pool in ("seed_pool", "evolved_pool") for i in tree.get(pool, [])
    }
    for epoch in tree.get("epochs", {}).values():
        hypotheses.update(epoch["trials"])
    return hypotheses


def ledger_info(project):
    from log_experiment import HEADER_V1, HEADER_V2, VALID_DECISIONS
    path = project_path(project / LEDGER)
    lines = [line.split("\t") for line in path.read_text().splitlines()
             if line.strip() and not line.startswith("#")] if path.is_file() else []
    header = lines[0] if lines else []
    bad, counts, dirty, decisions, parents = [], collections.Counter(), 0, [], set()
    links = {}
    for n, cells in enumerate(lines[1:], 2):
        row = dict(zip(header, cells))
        if (
            len(cells) != len(header)
            or not row.get("exp_id")
            or row.get("decision") not in VALID_DECISIONS
        ):
            bad.append(n)
            continue
        counts[row["exp_id"]] += 1
        dirty += int("-dirty" in row.get("git_sha", ""))
        if row.get("parent_id") not in (None, "-", ""):
            parents.add(row["parent_id"])
            links[row["exp_id"]] = row["parent_id"]
        decisions.append([row["exp_id"], row["decision"]])
    hypotheses = hypothesis_ids(project)
    cycles = set()
    visited = set()
    for start in links:
        node = start
        chain = {}
        while node in links and node not in visited:
            if node in chain:
                cycles.update(list(chain)[chain[node] :])
                break
            chain[node] = len(chain)
            node = links[node]
        visited.update(chain)
    return {
        "lineage_cycles": sorted(cycles),
        "columns": len(header),
        "known_schema": header in (HEADER_V1, HEADER_V2),
        "rows": max(0, len(lines) - 1),
        "valid_ids": len(counts),
        "dirty": dirty,
        "malformed_lines": bad,
        "duplicates": [i for i, n in counts.items() if n > 1],
        "unknown_parents": sorted(parents - hypotheses - set(counts)),
        "recent": decisions[-4:],
        "rejected": [
            i for i, d in decisions if d in ("bad", "discard", "pruned_in_ablation")
        ][-6:],
    }


def issues(project, goal, ledger, audit):
    errors = []
    gates = goal.get("quality_gates", {})
    if ledger["valid_ids"] < int(goal.get("min_experiments") or 0):
        errors.append("insufficient distinct valid experiments")
    if ledger["rows"] and (
        not ledger["known_schema"] or ledger["duplicates"] or ledger["malformed_lines"]
    ):
        errors.append("invalid or duplicate ledger entries")
    for name in goal.get("required_files", []):
        path = project_path(project / name)
        if not path.is_file() or not path.stat().st_size:
            errors.append(f"missing or empty: {name}")
    if gates.get("require_eval_lock_verify"):
        lock = read(project_path(project / LOCK), {})
        if not lock.get("active") or not lock.get("locked_files"):
            errors.append("missing, disabled or empty evaluation lock")
        else:
            from lock_eval_protocol import verify_lock_data

            if not verify_lock_data(project, lock)[0]:
                errors.append("evaluation protocol lock verification failed")
    if gates.get("require_peer_review") or gates.get("require_ablation_attribution"):
        from review_evidence import check

        errors.extend(check(project, goal))
    if ledger.get("lineage_cycles"):
        errors.append("cyclic ledger parents")
    if ledger["unknown_parents"]:
        errors.append("unknown ledger parents")
    tree = read(control_path(project, "HYPOTHESIS_TREE.json"), {})
    epoch = tree.get("epochs", {}).get(str(goal.get("goal_version")), {})
    if epoch and epoch["goal"] != version(goal):
        errors.append("goal changed without new goal_version")
    if any(
        c["status"] in ("reserved", "repair", "infra", "validation")
        for c in epoch.get("trials", {}).values()
    ):
        errors.append("pending research validation")
    if goal.get("approved_queue") and not epoch.get("queue_conclusion"):
        errors.append("approved queue awaiting results and conclusion")
    if goal.get("min_full_good_experiments"):
        from hypothesis_ctl import winners

        if (
            not epoch
            or len(winners(project, epoch)) < goal["min_full_good_experiments"]
        ):
            errors.append("insufficient confirmed current full results")
    if (
        goal.get("completed")
        and goal.get("codex_collaboration")
        and goal.get("conversation_id")
    ):
        old = tree.get("historical_completion", {})
        if old != {"goal": version(goal), "ledger": fingerprint(project / LEDGER)}:
            from research_cycle import resolved

            if not resolved(project, goal):
                errors.append(
                    "current Astra analysis and reason required before sign-off"
                )
    if gates.get("require_integrity_audit"):
        if audit.get("passed") is not True:
            errors.append("integrity audit incomplete")
        if not audit.get("evidence"):
            errors.append("audit missing evidence signatures")
        elif audit["evidence"] != evidence(project, audit.get("explicit_manuscripts")):
            errors.append("stale evidence signatures")
        if (
            audit.get("pillars", {})
            .get("I1_score_verification", {})
            .get("total_logged_trials")
            != ledger["rows"]
        ):
            errors.append("audit ledger coverage mismatch")
        for key in ("reproduction", "online", "alignment"):
            if (
                gates.get("require_" + key)
                and audit.get("coverage", {}).get(key) != "verified"
            ):
                errors.append(f"missing {key} coverage")
    return errors


def snapshot(project, record=False, decision=None):
    project = project_path(project)
    goal = read(control_path(project, GOAL))
    if not isinstance(goal, dict):
        raise ValueError("goal unavailable")
    folder = state_dir(project)
    watched = [control_path(project, f) for f in (GOAL, LEDGER, LOCK, AUDIT, "HYPOTHESIS_TREE.json")]
    def stamps():
        result = []
        for path in watched:
            try:
                info = path.stat()
                result.append((info.st_ino, info.st_mtime_ns, info.st_size))
            except FileNotFoundError:
                result.append(None)
        return result

    goal_file = control_path(project, GOAL)
    for attempt in range(3):
        initial = stamps()
        goal = read(goal_file)
        if not isinstance(goal, dict):
            raise ValueError("goal unavailable")
        ledger = ledger_info(project)
        audit = read(project_path(project / AUDIT), {})
        problems = issues(project, goal, ledger, audit)
        if not goal.get("completed") and goal.get("completed_at"):
            problems.append("previous completion metadata retained")
        if initial == stamps() and goal == read(goal_file):
            break
        if attempt == 2:
            raise RuntimeError("snapshot changed during inspection")
        time.sleep(0.04)
    revision = version(goal)
    report = dict(
        release=VERSION,
        project=str(project),
        mode=mode(project, goal),
        checked_at=now(),
        revision=revision,
        goal_version=goal.get("goal_version", 0),
        session_generation=int(goal.get("session_generation") or 1),
        handoff_generations=len(goal.get("handoff_history") or []),
        objective=goal.get("objective"),
        constraints=goal.get("constraints", {}),
        phase=goal.get("current_phase"),
        active=goal.get("active"),
        completed=goal.get("completed"),
        ledger=ledger,
        audit_rows=audit.get("pillars", {})
        .get("I1_score_verification", {})
        .get("total_logged_trials"),
        concerns=problems,
        candidate_ready=bool(goal.get("completed") and not problems),
    )
    if record:
        with exclusive(folder / ".state.lock"):
            if initial != stamps():
                raise RuntimeError("snapshot changed before recording")
            history = folder / "history" / revision
            if not (history / "goal.json").exists():
                save(history / "goal.json", goal)
            events = read(history / "decisions.json", [])
            if decision:
                events.append(dict(decision, at=now()))
                save(history / "decisions.json", events)
            latest = events[-1] if events else {}
            report["last_decision"] = latest
            summary = [
                "# Research handoff",
                str(report["objective"]),
                f"Revision {revision}",
                f"Phase {report['phase']} / mode {report['mode']}",
                f"Constraints {report['constraints']}",
                f"Recent decisions {ledger['recent']}",
                f"Rejected IDs {ledger['rejected']}",
                f"Open checks {problems}",
                f"Last decision {latest.get('decision', '-')}",
                f"Reason {latest.get('reason', '-')}",
                f"Next test {latest.get('next_test', '-')}",
                f"Remaining budget {latest.get('budget', '-')}",
            ]
            atomic(folder / "HANDOFF.md", "\n\n".join(summary) + "\n")
            save(folder / "status.json", report)
    return report
