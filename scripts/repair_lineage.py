"""Preview or apply an exact, provenance-checked parent correction for a re-evaluation."""

import argparse
import json
from pathlib import Path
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


def repair(p, exp_id, parent_id, apply=None):
    p = p.resolve()
    folder = state_dir(p)
    file = p / LEDGER
    with exclusive(folder / ".ledger.lock"), exclusive(folder / ".cycle.lock"):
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
        matches = {
            f: read(f)
            for f in (folder / "attempts").glob("*.json")
            if read(f).get("experiment", {}).get("exp_id") == exp_id
        }
        require(len(matches) == 1, "expected one execution record")
        path, record = next(iter(matches.items()))
        goal = read(p / GOAL)
        require(
            not goal.get("completed")
            and record["goal"] == version(goal)
            and record["experiment"] == {k: trial[k] for k in header[1:]},
            "attempt or goal mismatch",
        )
        require(
            cfg in record["files"]
            and all(fingerprint(p / k) == v for k, v in record["files"].items()),
            "registered config or artifact changed",
        )
        before = file.read_text()
        original = path.read_text()
        plan = dict(
            exp_id=exp_id,
            old_parent=old,
            parent=parent_id,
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
            cells = line.split("\t")
            if cells[1:2] == [exp_id] and cells[3:4] == [old]:
                cells[3] = parent_id
                lines[n] = "\t".join(cells)
                break
        else:
            raise ValueError("target row lost")
        backup = folder / "lineage" / token
        backup.mkdir(mode=0o700, parents=True, exist_ok=False)
        atomic(backup / LEDGER, before)
        atomic(backup / path.name, original)
        save(backup / "plan.json", plan)
        require(
            file.read_text() == before and path.read_text() == original,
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
