#!/usr/bin/env python3
"""Plan, verify, back up and apply a one-way project migration at an idle writer boundary."""
import argparse
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from ar_config import control_path, project_path
from research_state import (
    HUB_ROOT,
    GOAL,
    LEDGER,
    LOCK,
    atomic,
    digest,
    exclusive,
    fingerprint,
    read,
    save,
    state_dir,
    version,
)
from log_experiment import HEADER_V1, HEADER_V2, VALID_DECISIONS, VALID_TIERS
from hypothesis_ctl import TREE, require
from lock_eval_protocol import verify_lock_data

FILES = (LEDGER, TREE, GOAL)


def encode(data):
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def transform(text):
    rows = text.splitlines()
    require(rows, "empty experiment ledger")
    header = rows[0].split("\t")
    require(header in (HEADER_V1, HEADER_V2), "unknown experiment ledger")
    result = ["\t".join(HEADER_V2)]
    fixed = []
    ids = set()
    for index, line in enumerate(rows[1:], 2):
        if not line.strip() or line.startswith("#"):
            result.append(line)
            continue
        cells = line.split("\t")
        if (
            header == HEADER_V1
            and len(cells) == 9
            and line.count(r"\t") == 1
            and r"\t" in cells[-1]
        ):
            cells = cells[:-1] + cells[-1].split(r"\t")
            fixed.append(index)
        require(len(cells) == len(header), f"malformed ledger row {index}")
        row = dict(zip(header, cells))
        require(
            row["decision"] in VALID_DECISIONS
            and row["exp_id"].strip()
            and row["exp_id"] not in ids,
            f"invalid or duplicate trial {index}",
        )
        ids.add(row["exp_id"])
        if header == HEADER_V1:
            # Never guess full eligibility, parent or round from free text.
            match = re.match(r"^\[tier=(\w+)[,\]]", row["notes"])
            tier = (
                match.group(1)
                if match and match.group(1) in VALID_TIERS
                else "historical"
            )
            row.update(tier=tier, parent_id="-", round_idx="0")
        require(
            row["tier"] in (*VALID_TIERS, "historical")
            and row["parent_id"].strip()
            and re.fullmatch("[0-9]+", row["round_idx"]),
            f"invalid tier, parent or round at row {index}",
        )
        dest = [row[k] for k in HEADER_V2]
        require(
            [dest[HEADER_V2.index(k)] for k in header] == cells,
            "changed original columns",
        )
        result.append("\t".join(dest))
    return "\n".join(result) + "\n", len(ids), fixed


def control_files(p):
    """Use one layout throughout a migration. Never shadow existing root controls."""
    files = {}
    for k in (*FILES, LOCK):
        root = p / k
        f = control_path(p, k, write=k in FILES)
        require(
            f.is_relative_to(p) and f.name == k and f.resolve() == f
            and not root.is_symlink() and not f.is_symlink()
            and (not f.exists() or f.is_file()),
            "use regular control files",
        )
        require(f == root or not root.exists(), "conflicting project control files")
        files[k] = f
    return files


def locations(p, files):
    return {k: str(files[k].relative_to(p)) for k in FILES}


def checked_layout(p, info):
    files = control_files(p)
    expected = info.get("locations", {k: k for k in FILES})
    require(locations(p, files) == expected, "project control layout changed")
    return files


def checksums(p):
    files = control_files(p)
    return {k: fingerprint(files[k]) for k in FILES}


def bootstrap(p, source):
    """Read a separately supplied first goal without creating it in the project."""
    path = Path(source).expanduser()
    require(not path.is_symlink(), "use a regular bootstrap goal")
    path = project_path(path)
    require(path.is_file(), "missing bootstrap goal")
    raw = path.read_bytes()
    g = json.loads(raw)
    require(isinstance(g, dict), "expected a bootstrap goal object")
    require(g.setdefault("project", p.name) == p.name, "bootstrap project mismatch")
    require(isinstance(g.get("objective"), str) and g["objective"].strip(),
            "bootstrap objective required")
    require(g.get("goal_version", 0) in (0, 1), "expected a first goal")
    require(g.setdefault("completed", False) is False, "cannot bootstrap a completed project")
    active = g.setdefault("active", False)
    owner = g.setdefault("conversation_id", "")
    require(isinstance(active, bool) and isinstance(owner, str) and (not active or owner.strip()),
            "an active bootstrap goal needs a conversation_id")
    for key in ("required_files", "evidence_files"):
        names = g.get(key, [])
        require(isinstance(names, list), f"expected a list for {key}")
        for name in names:
            require(isinstance(name, str) and name.strip() and not Path(name).is_absolute()
                    and project_path(p / name).is_relative_to(p), "use project-relative files")
    return g, hashlib.sha256(raw).hexdigest()


def plan(p, phase=None, queue=None, docs=(), bootstrap_goal=None):
    p = project_path(p, write=True)
    files = control_files(p)
    before = {k: fingerprint(files[k]) for k in FILES}
    require(before[LEDGER] is not None, "missing experiment ledger")
    initial = None
    if bootstrap_goal is not None:
        require(before[GOAL] is None, "cannot replace an existing goal with --bootstrap-goal")
        g, initial = bootstrap(p, bootstrap_goal)
    else:
        g = read(files[GOAL])
        require(isinstance(g, dict) and g, "missing project contract, use --bootstrap-goal PATH")
    old = read(files[TREE])
    require(before[TREE] is None or isinstance(old, dict), "invalid hypothesis tree")
    text = files[LEDGER].read_text(encoding="utf-8")
    ledger, n, fixed = transform(text)
    if (
        before[GOAL] is not None
        and g.get("schema_version") == "3.2"
        and old and old.get("schema_version") == "3.0"
        and text.splitlines()[0].split("\t") == HEADER_V2
    ):
        return dict(status="current", before=before, rows=n), {}
    require(
        not old or old.get("schema_version") != "3.0" or not old["epochs"],
        "do not replace active decision history",
    )
    if g.get("quality_gates", {}).get("require_eval_lock_verify"):
        lock = read(files[LOCK], {})
        require(
            lock.get("active")
            and lock.get("locked_files")
            and verify_lock_data(p, lock)[0],
            "protocol lock needs repair",
        )
    for name in docs:
        f = project_path(p / name)
        require(
            f.is_file() and f.is_relative_to(p / "docs") and f.suffix == ".md",
            "only public project reports",
        )
    tree = read(HUB_ROOT / "templates" / TREE)
    tree["project"] = p.name
    if old:
        tree["history"].append(old)
    g.update(
        schema_version="3.2",
        goal_version=1 if initial else int(g.get("goal_version", 0)) + 1,
        research_mode="enforce",
        codex_collaboration=True,
    )
    removed = []
    if not g.get("completed"):
        for key in ("completed_at", "astra_sac_signoff_job_id", "manuscript_sha256"):
            if g.pop(key, None) is not None:
                removed.append(key)
    if phase:
        g["current_phase"] = phase
    if queue:
        require(not g.get("completed"), "closed project cannot receive a queue")
        g["approved_queue"] = queue
    if docs:
        g["evidence_files"] = list(dict.fromkeys([*g.get("evidence_files", []), *docs]))
    if initial and g.get("approved_queue"):
        # Existing trials do not describe the active queue. Wait for a new batch.
        g["imported_ledger_sha256"] = hashlib.sha256(ledger.encode()).hexdigest()
    if g.get("completed"):
        tree["historical_completion"] = dict(
            goal=version(g), ledger=hashlib.sha256(ledger.encode()).hexdigest()
        )
    outputs = {GOAL: encode(g), TREE: encode(tree), LEDGER: ledger}
    after = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in outputs.items()}
    require(
        files == control_files(p) and before == checksums(p),
        "input changed during preview",
    )
    info = dict(
        project=str(p),
        before=before,
        locations=locations(p, files),
        bootstrap_sha256=initial,
        after=after,
        protocol=fingerprint(files[LOCK]),
        rows=n,
        repaired_lines=fixed,
        archive=removed,
        goal_version=g["goal_version"],
        completed=g.get("completed"),
        phase=phase,
        queue=queue,
        docs=docs,
    )
    return dict(info, token=digest(info)), outputs


def restore_files(p, backup, info, names):
    p = project_path(p, write=True)
    backup = project_path(backup)
    files = checked_layout(p, info)
    saved = checksums(backup)
    current = checksums(p)
    names = tuple(names)
    require(saved == info["before"], "damaged backup")
    for k in names:
        require(
            current[k] == info["after"][k],
            "later changes require manual reconciliation",
        )
    for k in names:
        if saved[k] is None:
            files[k].unlink()
        else:
            atomic(files[k], (backup / k).read_bytes().decode())
            os.chmod(files[k], info["modes"][k])


def migrate(p, token=None, **options):
    p = project_path(p, write=True)
    require(p.is_dir(), "missing project directory")
    root = project_path(state_dir(p), write=True)
    with exclusive(root / ".tree.lock"), exclusive(root / ".ledger.lock"), exclusive(
        root / ".cycle.lock"
    ):
        info, outputs = plan(p, **options)
        if token is None or not outputs:
            return info
        require(token == info["token"], "stale preview, inspect new state")
        files = checked_layout(p, info)
        parent = project_path(root / "migrations", write=True)
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        backup = Path(tempfile.mkdtemp(dir=parent, prefix="v3-"))
        info["modes"] = {}
        for k in FILES:
            if info["before"][k] is not None:
                atomic(backup / k, files[k].read_bytes().decode())
                info["modes"][k] = files[k].stat().st_mode & 0o777
        save(backup / "manifest.json", info)
        with tempfile.TemporaryDirectory(dir=backup) as d:
            copy = Path(d)
            for k, v in outputs.items():
                atomic(copy / info["locations"][k], v)
            restore_files(copy, backup, info, FILES)
            require(checksums(copy) == info["before"], "restore rehearsal failed")
        require(
            checked_layout(p, info) == files
            and checksums(p) == info["before"]
            and fingerprint(files[LOCK]) == info["protocol"],
            "changed before migration",
        )
        written = []
        try:
            for k in FILES:
                require(
                    control_path(p, k, write=True) == files[k]
                    and not files[k].is_symlink()
                    and fingerprint(files[k]) == info["before"][k],
                    "concurrent write",
                )
                try:
                    atomic(files[k], outputs[k])
                except BaseException:
                    # A directory fsync can fail after replace has made the new file visible.
                    if fingerprint(files[k]) == info["after"][k]:
                        written.append(k)
                    raise
                written.append(k)
                if k in info["modes"]:
                    os.chmod(files[k], info["modes"][k])
            require(
                checked_layout(p, info) == files
                and checksums(p) == info["after"]
                and fingerprint(files[LOCK]) == info["protocol"],
                "changed during migration",
            )
        except BaseException:
            restore_files(p, backup, info, written[::-1])
            raise
        return dict(
            info, backup=str(backup), restored_copy_verified=True, status="migrated"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-dir", type=Path, required=True)
    parser.add_argument("--apply", metavar="PREVIEW_TOKEN")
    parser.add_argument(
        "--bootstrap-goal", type=Path,
        help="Private initial goal JSON for a project with a ledger and no RESEARCH_GOAL.json",
    )
    parser.add_argument("--phase")
    parser.add_argument("--approved-queue")
    parser.add_argument("--evidence", action="append", default=[])
    a = parser.parse_args()
    print(
        encode(
            migrate(
                a.project_dir,
                a.apply,
                bootstrap_goal=a.bootstrap_goal,
                phase=a.phase,
                queue=a.approved_queue,
                docs=a.evidence,
            )
        )
    )
