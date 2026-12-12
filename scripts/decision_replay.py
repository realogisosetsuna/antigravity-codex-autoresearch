"""Offline, blinded decision records. No model, project writes or data discovery."""

import argparse
import json
import re
from research_state import private_root, digest, read, save, exclusive
from pathlib import Path
from ar_config import project_path

ACTIONS = ("continue", "discriminate", "switch", "stop", "narrow")
MEASURES = (
    "missed_constraint",
    "repeated_rejection",
    "discriminates",
    "stop_condition",
    "false_completion",
    "blind_misuse",
    "duplicate_dispatch",
    "cross_project",
)


def require(ok):
    if not ok:
        raise ValueError("invalid blind case or duplicate observation")


def freeze(case):
    cutoff = case["cutoff"]
    require(
        type(cutoff) is int
        and cutoff >= 0
        and case["reference"]
        and set(case["reference"]) <= set(ACTIONS)
    )

    def clean(text):
        require(
            isinstance(text, str)
            and text.strip()
            and not re.search(
                r"[/\\]|https?:|20\d\d[-.年]|\.md\b|\.json|\.tsv|exp\d+|selected_best|答案|参考结论|后续结果|ground.truth|winner|full_good",
                text,
                re.I,
            )
        )
        return text

    rows = []
    for r in case["observations"]:
        require(type(r["at"]) is int)
        if r["at"] > cutoff:
            continue
        rows.append(
            dict(
                id=len(rows) + 1,
                control=clean(r["control"]),
                measurement=clean(r["measurement"]),
            )
        )
    require(rows)
    return dict(
        objective=clean(case["objective"]),
        constraints=[clean(i) for i in case["constraints"]],
        observations=rows,
    )


def run(key, op, data):
    require(re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", key))
    root = project_path(private_root() / "replay" / digest(key), write=True)
    for filename in ("private.json", "blind.json", ".lock"):
        require(not (root / filename).is_symlink())
    with exclusive(root / ".lock"):
        path = root / "private.json"
        if op == "freeze":
            require(not path.exists())
            packet = freeze(data)
            save(
                path,
                dict(
                    source=digest(data),
                    reference=data["reference"],
                    rubric=data["rubric"],
                    packet=digest(packet),
                    answers={},
                    ratings={},
                ),
            )
            save(root / "blind.json", packet)
            return packet
        book = read(path)
        require(book and digest(read(root / "blind.json")) == book["packet"])
        if op == "answer":
            i = digest(data)[:12]
            require(
                i not in book["answers"]
                and data["choice"] in ACTIONS
                and data["reason"].strip()
                and data["arm"]
            )
            book["answers"][i] = data
            save(path, book)
            return dict(id=i, choice=data["choice"], reason=data["reason"])
        i = data["id"]
        require(i in book["answers"])
        if op == "rate":
            require(
                data["rater"]
                and set(data["checks"]) == set(MEASURES)
                and all(type(v) is bool for v in data["checks"].values())
            )
            ratings = book["ratings"].setdefault(i, {})
            require(data["rater"] not in ratings)
            ratings[data["rater"]] = data["checks"]
            save(path, book)
            return dict(recorded=True)
        ratings = book["ratings"][i]
        require(len(ratings) >= 2)
        return dict(
            reference_match=book["answers"][i]["choice"] in book["reference"],
            disagreement=[
                k for k in MEASURES if len({v[k] for v in ratings.values()}) > 1
            ],
            answer=book["answers"][i],
            ratings=ratings,
        )


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("op", choices=("freeze", "answer", "rate", "report"))
    a.add_argument("key")
    a.add_argument("input", type=Path)
    args = a.parse_args()
    print(json.dumps(run(args.key, args.op, read(project_path(args.input))), ensure_ascii=False))
