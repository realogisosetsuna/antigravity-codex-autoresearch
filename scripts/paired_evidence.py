"""Deterministic within-item contrasts for explicitly registered scored trials."""

from hashlib import sha256
import math
import random
import re
from statistics import fmean


def index(data, deny):
    """Keep only numeric scores and opaque item keys; no raw examples or identifiers."""
    output = {}
    for split, items in data.items():
        if (
            not re.fullmatch(r"[\w.-]{1,96}", split)
            or deny.search(split)
            or not isinstance(items, list)
            or not 1 <= len(items) <= 4096
        ):
            continue
        scores = {}
        for item in items:
            if not isinstance(item, dict) or type(item.get("id")) not in (str, int):
                break
            key = sha256(str(item["id"]).encode()).hexdigest()
            if key in scores:
                break
            scores[key] = {
                k: v
                for k, v in item.items()
                if k not in ("seed", "id")
                and not k.endswith("_id")
                and not deny.search(k)
                and re.fullmatch(r"[\w.-]{1,64}", k)
                and type(v) in (int, float)
                and math.isfinite(v)
            }
        else:
            output[split] = scores
    return output


def contrast(pack, arms, split, metric):
    names = [x.strip() for x in arms.split(",")]
    if (
        len(set(names)) != len(names)
        or len(names) not in (2, 4)
        or metric in ("id", "ref_len")
    ):
        raise ValueError
    groups = []
    for name in names:
        sources = [
            s
            for s in pack["sources"].values()
            if s.get("arm") == name and split in s.get("samples", {})
        ]
        if not sources or len({s["seed"] for s in sources}) != len(sources):
            raise ValueError
        groups.append({s["seed"]: s for s in sources})
    seeds = sorted(groups[0])
    if len(seeds) > 24 or any(sorted(g) != seeds for g in groups):
        raise ValueError
    ref = groups[0][seeds[0]]
    keys = sorted(ref["samples"][split])
    if len(keys) < 2:
        raise ValueError
    vectors = []
    exp_ids = []
    for seed in seeds:
        cells = []
        exps = []
        for g in groups:
            s = g[seed]
            d = s["samples"][split]
            if (
                s["protocol"] != ref["protocol"]
                or sorted(d) != keys
                or any(
                    d[k].get("ref_len") != ref["samples"][split][k].get("ref_len")
                    for k in keys
                )
            ):
                raise ValueError
            cells.append([d[k][metric] for k in keys])
            exps.append(s["exp_id"])
        if len(set(exps)) != len(exps):
            raise ValueError
        exp_ids.append(exps)
        vectors.append(
            [sum(x * y for x, y in zip(row, (1, -1, -1, 1))) for row in zip(*cells)]
        )
    # Same item draw across all seeds. The interval is conditional on observed seeds.
    means = [fmean(x) for x in zip(*vectors)]
    rng = random.Random(42)
    boot = sorted(fmean(rng.choices(means, k=len(means))) for _ in range(2000))
    return dict(
        arms=names,
        exp_ids=exp_ids,
        protocol=ref["protocol"],
        split=split,
        metric=metric,
        contrast="A-B" if len(names) == 2 else "(A-B)-(C-D)",
        aggregation="unweighted item mean, original units. 2000 paired bootstrap draws, seed 42, conditional on observed training seeds. No multiplicity adjustment.",
        n_items=len(keys),
        seeds=seeds,
        per_seed=[fmean(x) for x in vectors],
        delta=fmean(means),
        item_percentile_95=[boot[49], boot[1949]],
    )
