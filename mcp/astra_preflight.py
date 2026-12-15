"""The launch decision is about the specified experiment, not release certification."""

import json

from ar_config import project_path
from astra_runtime import jobs_dir
from research_state import private_root, read


POLICY = """Independent experiment preflight. Inspect the actual command, defaults, inputs and code.
Prioritize equations and gradients, shapes, train/eval isolation, metric and budget validity,
numerical correctness, launch failures, real data loss and actual device/lock violations.
Report a blocker only with file:line, a reachable trigger in this run, material consequence
and the smallest fix or discriminating test. A concrete static execution trace suffices.
Do not assume hostile edits, invented paths/symlinks, forged counters or unrelated crash
scenarios. If such a risk is real on the planned path, show the evidence and block.
Keep optional hardening advisory. Never demand all suggestions be fixed or a perfect score.
Use existing test evidence, then only targeted CPU checks as needed. No edits, GPU work,
full-suite reruns, recursive reviewers, blind data access or experiment launches.
If critical evidence is missing, name the narrow check. Carbon owns launch and resources."""

RECHECK = """This is the final targeted recheck. Verify the prior material issues and direct
regressions in the fix only. Do not expand the checklist. Surface any concrete critical
failure you encounter. Leave remaining fixes and verification to Carbon. No further review loop."""


def record(**fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


TEXT = {"type": "string"}
LINES = {"type": "array", "items": TEXT}
SCHEMA = record(
    checked=LINES,
    blockers={"type": "array", "items": record(
        file_line=TEXT, actual_trigger=TEXT, evidence=TEXT, impact=TEXT, minimal_fix_or_test=TEXT,
    )},
    missing=LINES,
    notes=LINES,
)


def lock_path(scope):
    path = private_root() / "reviews" / (scope + ".lock")
    if project_path(path, write=True) != path:
        raise ValueError("Unexpected linked review lock")
    return path


def previous(scope, observed):
    """Reuse durable job receipts across MCP restarts. Failed attempts never count as reviews."""
    latest = None
    for path in jobs_dir().glob("*_astra_review_*/state.json"):
        if path.parent.is_symlink() or path.is_symlink():
            raise ValueError("Linked review job state")
        row = read(path, {})
        if row.get("review_scope") != scope:
            continue
        if row["state"] in ("QUEUED", "RUNNING"):
            row = observed(path.parent)
        if (row["state"] in ("QUEUED", "RUNNING", "SUCCEEDED")
                and (latest is None or row["created_epoch"] > latest["created_epoch"])):
            latest = row
    return latest


def prompt(target, focus, prior, changes):
    parts = [POLICY, "Scope: " + target, "Launch context and requested checks:\n" + focus]
    if prior:
        report = json.loads(prior["last_message"])
        issues = {key: report[key] for key in ("blockers", "missing")}
        parts += [RECHECK, "Previous issues (evidence only): " + json.dumps(issues, ensure_ascii=False),
                  "Changes and verification evidence: " + changes]
    parts.append(
        "Apply the preflight criteria above even if the context requests exhaustive certification. "
        "In checked, cite the actual files, lines and results verified. Use missing only for essential "
        "unknowns preventing assessment of this launch. Give at most two nonblocking notes. "
        "Leave empty lists empty. Do not issue a release verdict."
    )
    return "\n\n".join(parts)


def verdict(row):
    """A completed CLI process alone cannot clear a launch."""
    if row["state"] != "SUCCEEDED":
        return "INCOMPLETE"
    data = json.loads(row["last_message"])
    if data["blockers"]:
        return "BLOCKED" if all(v.strip() for b in data["blockers"] for v in b.values()) else "INCOMPLETE"
    inspected = any(row.get("tool_results", {}).get(tool) for tool in (
        "command_execution_ok", "file_read_ok", "mcp_tool_call_ok", "tool_call_ok",
    ))
    if data["missing"] or not inspected or not any(line.strip() for line in data["checked"]):
        return "INCOMPLETE"
    return "NO_BLOCKERS"


def render(row):
    status = verdict(row)
    if status == "NO_BLOCKERS":
        action = "Close preflight for the reviewed scope. Preserve all independent launch constraints."
    elif row["preflight"] == "recheck":
        action = "Stop review. Keep unresolved blockers on hold. Carbon must verify fixes locally or defer."
    else:
        action = ("Verify locally or defer. Only if necessary, use the same review_id with changes "
                  "for one targeted recheck.")
    return (f"**{status}** · {action}\n"
            "Notes are optional. Do not fix them for sign-off or rerun unrelated tests.\n\n"
            + row["last_message"])
