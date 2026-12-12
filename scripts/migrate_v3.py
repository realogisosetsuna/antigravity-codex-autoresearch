#!/usr/bin/env python3
"""Plan, verify, back up and apply a one-way project migration at an idle writer boundary."""
import argparse
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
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
            and row["exp_id"]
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
        dest = [row[k] for k in HEADER_V2]
        require(
            [dest[HEADER_V2.index(k)] for k in header] == cells,
            "changed original columns",
        )
        result.append("\t".join(dest))
    return "\n".join(result) + "\n", len(ids), fixed


def checksums(p):
    return {k: fingerprint(p / k) for k in FILES}


def plan(p, phase=None, queue=None, docs=()):
    for k in FILES:
        require(not (p / k).is_symlink(), "use regular control files")
    before = checksums(p)
    g = read(p / GOAL)
    old = read(p / TREE)
    require(g and (p / LEDGER).is_file(), "missing project contract or ledger")
    if g.get("schema_version") == "3.2" and old and old.get("schema_version") == "3.0":
        return dict(status="current", before=before), {}
    require(
        not old or old.get("schema_version") != "3.0" or not old["epochs"],
        "do not replace active decision history",
    )
    if g.get("quality_gates", {}).get("require_eval_lock_verify"):
        lock = read(p / LOCK, {})
        require(
            lock.get("active")
            and lock.get("locked_files")
            and verify_lock_data(p, lock)[0],
            "protocol lock needs repair",
        )
    for name in docs:
        f = (p / name).resolve()
        require(
            f.is_file() and f.is_relative_to(p / "docs") and f.suffix == ".md",
            "only public project reports",
        )
    ledger, n, fixed = transform((p / LEDGER).read_text())
    tree = read(HUB_ROOT / "templates" / TREE)
    tree["project"] = p.name
    if old:
        tree["history"].append(old)
    g.update(
        schema_version="3.2",
        goal_version=int(g.get("goal_version", 0)) + 1,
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
    if g.get("completed"):
        tree["historical_completion"] = dict(
            goal=version(g), ledger=hashlib.sha256(ledger.encode()).hexdigest()
        )
    outputs = {GOAL: encode(g), TREE: encode(tree), LEDGER: ledger}
    after = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in outputs.items()}
    require(before == checksums(p), "input changed during preview")
    info = dict(
        project=str(p),
        before=before,
        after=after,
        protocol=fingerprint(p / LOCK),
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
    saved = {k: fingerprint(backup / k) for k in FILES}
    require(saved == info["before"], "damaged backup")
    for k in names:
        require(
            fingerprint(p / k) == info["after"][k],
            "later changes require manual reconciliation",
        )
    for k in names:
        if saved[k] is None:
            (p / k).unlink()
        else:
            atomic(p / k, (backup / k).read_bytes().decode())
            os.chmod(p / k, info["modes"][k])


def migrate(p, token=None, **options):
    p = p.resolve()
    root = state_dir(p)
    with exclusive(root / ".tree.lock"), exclusive(root / ".ledger.lock"), exclusive(
        root / ".cycle.lock"
    ):
        info, outputs = plan(p, **options)
        if token is None or not outputs:
            return info
        require(token == info["token"], "stale preview, inspect new state")
        parent = root / "migrations"
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        backup = Path(tempfile.mkdtemp(dir=parent, prefix="v3-"))
        info["modes"] = {}
        for k in FILES:
            if info["before"][k] is not None:
                atomic(backup / k, (p / k).read_bytes().decode())
                info["modes"][k] = (p / k).stat().st_mode & 0o777
        save(backup / "manifest.json", info)
        with tempfile.TemporaryDirectory(dir=backup) as d:
            copy = Path(d)
            for k, v in outputs.items():
                atomic(copy / k, v)
            restore_files(copy, backup, info, FILES)
            require(checksums(copy) == info["before"], "restore rehearsal failed")
        require(
            checksums(p) == info["before"]
            and fingerprint(p / LOCK) == info["protocol"],
            "changed before migration",
        )
        written = []
        try:
            for k in FILES:
                require(fingerprint(p / k) == info["before"][k], "concurrent write")
                atomic(p / k, outputs[k])
                written.append(k)
                if k in info["modes"]:
                    os.chmod(p / k, info["modes"][k])
            require(
                checksums(p) == info["after"]
                and fingerprint(p / LOCK) == info["protocol"],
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
    parser.add_argument("--phase")
    parser.add_argument("--approved-queue")
    parser.add_argument("--evidence", action="append", default=[])
    a = parser.parse_args()
    print(
        encode(
            migrate(
                a.project_dir,
                a.apply,
                phase=a.phase,
                queue=a.approved_queue,
                docs=a.evidence,
            )
        )
    )
