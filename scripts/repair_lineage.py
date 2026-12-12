"""Preview or apply an exact, provenance-checked parent correction for a re-evaluation."""

import argparse
import json
from pathlib import Path
from ar_config import control_path, project_path
from log_experiment import HEADER_V2, parse_ledger
from research_state import (
    GOAL,
    LEDGER,
    atomic,
    digest,
    exclusive,
    fingerprint,
    ledger_info,
    now,
    read,
    save,
    state_dir,
    version,
)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def private_path(folder, name):
    """Keep locks, receipts and backups inside this project's private state."""
    path = folder / name
    require(project_path(path, write=True) == path, "linked private state path")
    return path


def repair(p, exp_id, parent_id, apply=None):
    p = project_path(p, write=True)
    require(p.is_dir(), "missing project directory")
    folder = state_dir(p)
    with (
        exclusive(private_path(folder, ".tree.lock")),
        exclusive(private_path(folder, ".ledger.lock")),
        exclusive(private_path(folder, ".cycle.lock")),
    ):
        file = control_path(p, LEDGER, write=True)
        goal_path = control_path(p, GOAL)
        goal = read(goal_path)
        require(isinstance(goal, dict) and goal and not goal.get("completed"),
                "expected an open project goal")
        info = ledger_info(p)
        header, rows = parse_ledger(file)
        require(
            header == HEADER_V2
            and not file.is_symlink()
            and not info["malformed_lines"]
            and not info["duplicates"],
            "requires clean 13-column ledger",
        )
        by_id = {x["exp_id"]: x for x in rows}
        require(exp_id in by_id, "unknown experiment ID")
        trial = by_id[exp_id]
        old = trial["parent_id"]
        require(
            old in info["unknown_parents"]
            and parent_id in by_id
            and old.split("_")[0] == parent_id.split("_")[0],
            "require exact existing parent with same trial number as missing reference",
        )
        cfg = trial["config_summary"].split(";")[0].strip()
        require(
            cfg
            and [
                x["exp_id"]
                for x in rows[: rows.index(trial)]
                if x["config_summary"].split(";")[0].strip() == cfg
            ]
            == [parent_id],
            "need a unique earlier match for the same config",
        )
        # Imported rows do not acquire a receipt just because their IDs match.
        attempts = private_path(folder, "attempts")
        matches = {}
        for item in attempts.glob("*.json"):
            path = private_path(attempts, item.name)
            require(path.is_file(), "expected a regular execution record")
            record = read(path)
            if record.get("experiment", {}).get("exp_id") == exp_id:
                matches[path] = record
        require(len(matches) == 1, "expected one execution record")
        path, record = next(iter(matches.items()))
        require(
            record["goal"] == version(goal)
            and record["experiment"] == {k: trial[k] for k in header[1:]},
            "attempt or goal mismatch",
        )
        require(
            cfg in record["files"]
            and all(
                v and fingerprint(project_path(p / k)) == v
                for k, v in record["files"].items()
            ),
            "registered config or artifact changed",
        )
        before = file.read_bytes().decode("utf-8")
        original = path.read_bytes().decode("utf-8")
        plan = dict(
            exp_id=exp_id,
            old_parent=old,
            parent=parent_id,
            goal_path=str(goal_path.relative_to(p)),
            ledger=fingerprint(file),
            attempt=fingerprint(path),
            config=cfg,
            config_sha=record["files"][cfg],
        )
        token = digest([str(p), plan])
        if not apply:
            return dict(plan, token=token)
        require(apply == token, "stale preview")
        lines = before.splitlines(keepends=True)
        for n, line in enumerate(lines):
            if line.lstrip().startswith("#"):
                continue
            cells = line.split("\t")
            if cells[1:2] == [exp_id] and cells[3:4] == [old]:
                cells[3] = parent_id
                lines[n] = "\t".join(cells)
                break
        else:
            raise ValueError("target row lost")
        backup = private_path(folder, Path("lineage") / token)
        backup.mkdir(mode=0o700, parents=True, exist_ok=False)
        atomic(backup / LEDGER, before)
        atomic(backup / path.name, original)
        save(backup / "plan.json", plan)
        require(
            control_path(p, LEDGER, write=True) == file
            and control_path(p, GOAL) == goal_path
            and read(goal_path) == goal
            and private_path(attempts, path.name) == path
            and file.read_bytes() == before.encode("utf-8")
            and path.read_bytes() == original.encode("utf-8"),
            "inputs changed during preview",
        )
        record["experiment"]["parent_id"] = parent_id
        try:
            save(path, record)
            atomic(file, "".join(lines))
            after = ledger_info(p)
            require(
                not after["lineage_cycles"]
                and after["rows"] == info["rows"]
                and old not in after["unknown_parents"],
                "invalid repair",
            )
            save(
                backup / "applied.json",
                dict(at=now(), ledger=fingerprint(file), attempt=fingerprint(path)),
            )
        except BaseException:
            atomic(path, original)
            atomic(file, before)
            raise
        return dict(plan, backup=str(backup), applied=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-dir", type=Path, required=True)
    parser.add_argument("--exp-id", required=True)
    parser.add_argument("--parent-id", required=True)
    parser.add_argument("--apply")
    a = parser.parse_args()
    print(json.dumps(repair(a.project_dir, a.exp_id, a.parent_id, a.apply), indent=2))
