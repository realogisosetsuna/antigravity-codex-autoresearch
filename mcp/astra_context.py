"""Decide a per-command window. No project data or model prompts are ingested by the estimator."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from datetime import datetime, timedelta, timezone

from ar_config import HUB_ROOT, control_path, get_runtime_profile
from research_state import digest, private_root, read, save

PROFILES = ("inherit", "standard", "extended", "auto")
COUNT = {"type": "integer", "minimum": 0, "maximum": 1000000000}
KINDS = ("papers", "code", "results", "other")
BUDGET = {
    "type": "object",
    "description": "Optional token estimates. Count only additional evidence that must coexist, not text already in the prompt. Do not pass paths or source content.",
    "properties": {
        "evidence": {
            "type": "object",
            "additionalProperties": False,
            "properties": {key: COUNT for key in KINDS},
        },
        "tool_tokens": COUNT,
        "reply_tokens": COUNT,
        "history_tokens": COUNT,
        "requires_joint_context": {
            "type": "boolean",
            "description": "True only when evidence cannot be reviewed in chunks.",
        },
    },
    "additionalProperties": False,
}
FIELDS = {
    "context_profile": {
        "type": "string",
        "enum": list(PROFILES),
        "description": "Omit for project policy (default auto). inherit uses CLI settings. standard/extended request the model's default/maximum. auto considers context_budget independently of reasoning effort. Resume retains the thread window.",
    },
    "context_budget": BUDGET,
}


def home():
    # Use the same home as the Codex worker, even from an ordinary login shell.
    profile = get_runtime_profile()
    if profile.isolated_mode:
        return profile.codex_home
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()


def limits(model):
    try:
        cache = home() / "models_cache.json"
        if cache.is_symlink():
            return None
        meta = read(cache, {})
        row = next(m for m in meta["models"] if m["slug"] == model)
        std, large, pct = (
            row[k] for k in ("context_window", "max_context_window", "effective_context_window_percent")
        )
        if all(type(v) is int for v in (std, large, pct)) and 0 < std <= large and 0 < pct <= 100:
            return {"standard": std, "extended": large, "percent": pct}
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        pass
    return None


def policy(project):
    try:
        config = read(HUB_ROOT / "config/context.local.json", {})
        selected = config.get("projects", {}).get(str(project), config.get("default", "auto"))
        if selected in PROFILES:
            return selected
    except (ValueError, OSError, AttributeError):
        pass
    return "invalid"


def thread_file(owner, project, thread):
    return private_root() / "context" / (digest([str(owner), str(project), thread]) + ".json")


def previous(owner, project, thread):
    if not thread:
        return {}
    try:
        item = read(thread_file(owner, project, thread), {})
        if isinstance(item, dict):
            return item
    except (ValueError, OSError):
        pass
    return {}


def budget(raw, prompt, prior):
    if not isinstance(raw, dict) or set(raw) - set(BUDGET["properties"]):
        raise ValueError("Invalid context_budget fields")
    evidence = raw.get("evidence", {})
    joint = raw.get("requires_joint_context", False)
    if type(joint) is not bool or not isinstance(evidence, dict) or set(evidence) - set(KINDS):
        raise ValueError("Invalid context_budget evidence or requires_joint_context")
    counts = dict(
        history=raw.get("history_tokens", prior.get("history_tokens") or 0),
        tools=raw.get("tool_tokens", 16384),
        reply=raw.get("reply_tokens", 8192),
        **evidence,
    )
    if any(type(v) is not int or not 0 <= v <= COUNT["maximum"] for v in counts.values()):
        raise ValueError("Context estimates must be nonnegative integer token counts")
    # Rough mixed-language estimate, explicitly separate from client-reported usage.
    counts["prompt"] = (len(prompt.encode("utf-8")) + 2) // 3
    counts["instruction_reserve"] = 0 if counts["history"] else 16384
    return counts, joint


def decide(args, model, prompt, project, owner, thread=None):
    mode = policy(project)
    requested = args.get("context_profile", mode)
    if "context_profile" in args and requested not in PROFILES:
        raise ValueError("Unsupported context_profile")
    prior = previous(owner, project, thread)
    counts, joint = budget(args.get("context_budget", {}), prompt or "", prior)
    estimate = sum(counts.values())
    cap = limits(model)
    plan = dict(
        profile=requested,
        source="call" if "context_profile" in args else "policy",
        estimated_tokens=estimate,
        breakdown=counts,
        requires_joint_context=joint,
        suggested="inherit",
        requested_window=None,
        expected_effective=None,
        observed_effective=None,
        verification="pending",
        limits=cap,
    )
    if not cap or (mode == "invalid" and "context_profile" not in args):
        plan["reason"] = "missing_model_limits" if not cap else "invalid_local_policy"
        return plan
    std = cap["standard"] * cap["percent"] // 100
    maximum = cap["extended"] * cap["percent"] // 100
    threshold = std * 70 // 100
    if estimate > maximum or (estimate > threshold and not joint):
        suggestion, reason = "split", "reduce_or_partition_evidence"
    elif estimate > threshold and cap["extended"] > cap["standard"]:
        suggestion, reason = "extended", "joint_evidence_above_threshold"
    else:
        suggestion, reason = "standard", "within_standard_budget"
    plan.update(suggested=suggestion, reason=reason, threshold=threshold)
    selected = requested
    if thread:
        # A project-wide policy change must not resize a conversation mid-turn.
        pinned = prior.get("window") if prior.get("model") == model else None
        if "context_profile" in args and selected in ("standard", "extended") and pinned != cap[selected]:
            raise ValueError("Window change on resume requires a handoff to a new thread")
        if type(pinned) is int and 0 < pinned <= cap["extended"]:
            if estimate > pinned * cap["percent"] // 100:
                raise ValueError("Resume exceeds capacity. Use a fresh handoff or split evidence.")
            plan.update(requested_window=pinned, reason="preserve_thread")
        else:
            plan.update(reason="untracked_thread_inherits_cli")
    else:
        if selected == "auto":
            if suggestion == "split" and estimate > std:
                raise ValueError(
                    "Estimated context exceeds selected capacity. Split or summarize evidence before submitting."
                )
            selected = "standard" if suggestion == "split" else suggestion
        if selected in ("standard", "extended"):
            plan["requested_window"] = cap[selected]
    if plan["requested_window"]:
        plan["expected_effective"] = plan["requested_window"] * cap["percent"] // 100
    return plan


def describe(plan):
    if not plan:
        return ""
    return (
        f"context={plan['profile']} | requested={plan['requested_window'] or 'CLI'} | "
        f"effective={plan['observed_effective'] or 'unknown'} ({plan['verification']}) | "
        f"estimate={plan['estimated_tokens']} | suggest={plan['suggested']} | {plan['reason']}"
    )


USAGE_KEYS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")


def numeric_usage(data):
    return {k: data[k] for k in USAGE_KEYS if type(data.get(k)) is int and data[k] >= 0}


def session_path(thread):
    # Only locate the CLI session created for this exact job. UUIDv7 encodes the start date.
    if not isinstance(thread, str) or not re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}", thread
    ):
        return None
    day = datetime.fromtimestamp(int(thread[:13].replace("-", ""), 16) / 1000, timezone.utc)
    sessions = home() / "sessions"
    if sessions.is_symlink():
        return None
    for offset in (0, -1, 1):
        directory = sessions / (day + timedelta(days=offset)).strftime("%Y/%m/%d")
        if not directory.resolve().is_relative_to(sessions.resolve()):
            continue
        for path in directory.glob("rollout-*-" + thread + ".jsonl"):
            if (
                not path.is_symlink()
                and path.is_file()
                and path.resolve().is_relative_to(sessions.resolve())
            ):
                return path
    return None


def session_metrics(thread, start):
    """Read only usage events from a bounded tail. Never report a previous turn's window."""
    path = session_path(thread)
    if not path:
        return {}
    info = {}
    compactions = 0
    with path.open("rb") as stream:
        start_byte = max(0, path.stat().st_size - 4 * 1024 * 1024)
        prior = None if start_byte else {}
        if start_byte:
            stream.seek(start_byte)
            stream.readline()
        for line in stream:
            if not any(x in line for x in (b'"token_count"', b'"compacted"', b'"task_started"')):
                continue
            try:
                record = json.loads(line)
                payload = record["payload"]
                if datetime.fromisoformat(record["timestamp"].replace("Z", "+00:00")).timestamp() < start:
                    if record["type"] == "event_msg" and payload.get("type") == "token_count":
                        totals = (payload.get("info") or {}).get("total_token_usage")
                        if isinstance(totals, dict):
                            prior = numeric_usage(totals)
                    continue
                if record["type"] == "compacted":
                    compactions += 1
                elif record["type"] == "event_msg" and payload.get("type") == "task_started":
                    if info.get("started"):
                        return {}  # Ambiguous concurrent turns, do not attribute another task's usage.
                    info = {"started": True}
                    w = payload.get("model_context_window")
                    if type(w) is int and w > 0:
                        info["observed_effective"] = w
                    compactions = 0
                elif record["type"] == "event_msg" and payload.get("type") == "token_count":
                    event = payload.get("info") or {}
                    w = event.get("model_context_window")
                    if type(w) is int and w > 0:
                        info["observed_effective"] = w
                    totals = numeric_usage(event.get("total_token_usage") or {})
                    if prior is not None and totals:
                        info["turn_usage"] = {
                            k: v - prior.get(k, 0) for k, v in totals.items() if v >= prior.get(k, 0)
                        }
                    usage = event.get("last_token_usage") or {}
                    if type(usage.get("total_tokens")) is int:
                        info["history_tokens"] = usage["total_tokens"]
            except (KeyError, AttributeError, ValueError, TypeError):
                continue
    if info.pop("started", False):
        info["compactions"] = compactions
    return info


def finish(state, usage):
    """Best-effort telemetry only. An unavailable report must never replay a command."""
    plan = state["context"]
    thread = state.get("thread_id")
    plan["verification"] = "unknown"
    plan["cli_usage"] = numeric_usage(usage)
    if not thread:
        return
    try:
        plan.update(session_metrics(thread, state["created_epoch"]))
    except (OSError, ValueError, OverflowError) as exc:
        plan["telemetry_error"] = type(exc).__name__
    actual, expected = plan["observed_effective"], plan["expected_effective"]
    pinned = plan["requested_window"]
    if actual:
        plan["verification"] = (
            "observed" if not expected else ("verified" if actual == expected else "mismatch")
        )
        if plan["limits"] and actual != expected:
            # Pin an inherited CLI window only if the effective value maps exactly to nominal tokens.
            pct = plan["limits"]["percent"]
            candidate, remainder = divmod(actual * 100, pct)
            pinned = candidate if not remainder and candidate <= plan["limits"]["extended"] else None
    if state["state"] == "SUCCEEDED":
        record = dict(
            window=pinned,
            history_tokens=plan.get("history_tokens"),
            model=state["model"],
            research_role=state.get("research_role"),
            goal_revision=state.get("goal_revision"),
            sandbox_mode=state.get("sandbox_mode"),
            preflight=state.get("preflight"),
        )
        save(thread_file(state["owner"], state["project"], thread), record)
        if state["owner"] != state["project"] and control_path(Path(state["project"]), "RESEARCH_GOAL.json").is_file():
            save(thread_file(state["project"], state["project"], thread), record)
