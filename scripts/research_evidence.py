"""Build a scoped evidence snapshot and serve it over local MCP. No model-supplied paths."""

import hashlib
import json
import math
from pathlib import Path
import re
import sys
import paired_evidence
from ar_config import HUB_ROOT
from log_experiment import parse_ledger
from research_state import LEDGER, read, state_dir

DENY = re.compile(
    r"blind|held.?out|holdout|vault|sealed|private|secret|password|token\b|credential|api.?key|auth\.|agents?\.md|\.env",
    re.I,
)
FIELDS = "exp_id parent_id tier git_sha hypothesis config_summary primary_metric guardrail_metrics".split()
REDACT = re.compile(
    r"(?i)https?://\S+|(?:/mnt/|/home/|/root/)\S+|AIza[\w-]{25,}|sk-[\w-]{12,}|(?:api[_-]?key|secret|password|access[_-]?token|bearer|authorization|credential|private key).*"
)


def clean(s):
    return REDACT.sub("[omitted]", str(s))


def trials(p):
    return [
        {k: clean(row.get(k, ""))[:1600] for k in FIELDS}
        for row in parse_ledger(p / LEDGER)[1]
    ]


def recall(rows, n=10):
    """Rank leads, never assume a matching ID prefix proves an actual relationship."""

    def terms(row):
        return set(
            re.findall(
                r"[a-z]+\d*|\d+h", (row["exp_id"] + " " + row["config_summary"]).lower()
            )
        ) - {"configs", "yaml", "min", "simple", "cams", "phase"}

    recent = rows[-12:]

    def weight(row):
        t = terms(row)
        head = row["exp_id"].split("_")[0]
        return max(
            100 * (row["exp_id"] == r["parent_id"])
            + 30 * (head == r["parent_id"].split("_")[0])
            + 15
            * (
                bool(row["config_summary"])
                and row["config_summary"] == r["config_summary"]
            )
            + len(t & terms(r)) / max(1, len(t | terms(r)))
            + i / 100
            for i, r in enumerate(recent)
        )

    return sorted(reversed(rows[:-12]), key=weight, reverse=True)[:n]


def allowed(p, name):
    f = Path(name)
    if (
        f.is_absolute()
        or not f.parts
        or any(x.startswith(".") for x in f.parts)
        or DENY.search(name)
    ):
        raise ValueError
    if name != "RESEARCH_PLAN.md" and f.parts[0] not in (
        "docs",
        "paper",
        "configs",
        "scripts",
        "src",
        "runs",
        "results",
    ):
        raise ValueError
    if f.suffix not in (
        ".md",
        ".tex",
        ".py",
        ".json",
        ".yaml",
        ".yml",
        ".csv",
        ".tsv",
    ) or (f.parts[0] in ("runs", "results") and f.suffix != ".json"):
        raise ValueError
    path = p / f
    # Only the top-level runs mount may be a symlink.
    root = (p / "runs").resolve() if f.parts[0] == "runs" else p
    expected = root / Path(*f.parts[1:]) if f.parts[0] == "runs" else path
    if (
        path.resolve() != expected
        or DENY.search(str(expected.relative_to(root)))
        or not path.is_file()
        or path.stat().st_size > 4 * 1024**2
    ):
        raise ValueError
    return path


def metrics(data, prefix=""):
    if isinstance(data, dict):
        for k, v in data.items():
            if re.fullmatch(r"[\w.%+-]{1,90}", k) and not DENY.search(k):
                yield from metrics(v, prefix + k + ".")
    elif type(data) in (int, float) and math.isfinite(data):
        yield prefix[:-1] + "=" + str(data)


def build(p, g, rows):
    p = p.resolve()
    sources = {}
    unavailable = []
    files = {x: (None, "goal", "") for x in g.get("evidence_files", [])}
    if (p / "RESEARCH_PLAN.md").is_file():
        files["RESEARCH_PLAN.md"] = (None, "plan", "")
    ids = {x["exp_id"] for x in rows}
    for f in sorted((state_dir(p) / "attempts").glob("*.json")):
        a = read(f, {})
        eid = a.get("experiment", {}).get("exp_id")
        if eid in ids:
            for name, sha in a.get("files", {}).items():
                files[name] = (sha, eid, a.get("seed"))
    paired = {}
    for spec in read(HUB_ROOT / "config/evidence.local.json", {}).get(str(p), []):
        eid = spec["exp_id"]
        if (
            eid in ids
            and spec.get("arm")
            and spec.get("protocol")
            and type(spec.get("seed")) is int
        ):
            paired[spec["file"]] = spec
        if eid in ids and spec["file"] not in files:
            files[spec["file"]] = (spec["sha256"], eid, spec.get("seed"))
    total = 0
    for name, (want, eid, seed) in files.items():
        try:
            raw = allowed(p, name).read_bytes()
            sha = hashlib.sha256(raw).hexdigest()
            if want and sha != want:
                raise ValueError
            extra = {}
            if name in paired:
                spec = paired[name]
                if (
                    sha != spec["sha256"]
                    or eid != spec["exp_id"]
                    or not name.endswith(".json")
                    or (seed is not None and str(seed) != str(spec["seed"]))
                ):
                    raise ValueError
                samples = paired_evidence.index(json.loads(raw), DENY)
                extra = dict(
                    arm=spec["arm"], protocol=spec["protocol"], samples=samples
                )
                seed = spec["seed"]
                lines = [
                    f"{k}: n={len(v)}, fields={sorted(set.intersection(*(set(x) for x in v.values())))}"
                    for k, v in samples.items()
                ]
                total += len(raw)
            elif name.endswith(".json"):
                lines = list(metrics(json.loads(raw)))
            else:
                lines = [clean(x)[:1200] for x in raw.decode().splitlines()]
            total += sum(len(x) for x in lines)
            if not lines or total > 12000000:
                raise ValueError
            sources["s" + str(len(sources) + 1)] = dict(
                file=clean(name),
                sha256=sha,
                exp_id=eid,
                seed=seed,
                lines=lines,
                **extra,
            )
        except (ValueError, OSError, RecursionError, OverflowError):
            unavailable.append(eid)
    return dict(rows=rows, sources=sources, unavailable=sorted(set(unavailable)))


def catalog(pack):
    return {
        k: {
            **{a: b for a, b in s.items() if a not in ("lines", "samples")},
            "line_count": len(s["lines"]),
        }
        for k, s in pack["sources"].items()
    }


TOOLS = {
    "paired_statistics": (
        "Check paired raw item means. Pass 2 or 4 comma-separated arm labels from list_sources, identical split and metric key from read_source. Returns A-B or (A-B)-(C-D), per-seed deltas and item bootstrap interval in original units. Incompatible samples, protocol or seeds fail.",
        ["arms", "split", "metric"],
        [],
    ),
    "find_experiments": (
        "Search ALL ledger rows newest first. Space-separated terms, all required. Use a trial prefix, mechanism, metric or seed.",
        ["query"],
        ["offset"],
    ),
    "list_sources": (
        "Enumerate approved reports, configs and numeric result sources with SHA256. Optional substring.",
        [],
        ["query", "offset"],
    ),
    "search_sources": (
        "Find a literal substring across all accessible sources. Returns source and line numbers.",
        ["query"],
        ["offset"],
    ),
    "compare_metrics": (
        "Read numeric JSON metrics across source IDs in one call. Query uses space-separated required substrings, e.g. a split and metric. Optional sources is a comma-separated ID list. Results include original paths and line numbers.",
        ["query"],
        ["sources", "offset"],
    ),
    "read_source": (
        "Read a source by ID from list_sources. Offset is zero-based line number.",
        ["source"],
        ["offset"],
    ),
}


def lookup(pack, name, args):
    query = args.get("query", "").lower()
    offset = args.get("offset", 0)
    if type(offset) != int or offset < 0 or len(query) > 300:
        raise ValueError
    if name == "paired_statistics":
        hits = [paired_evidence.contrast(pack, **args)]
    elif name == "find_experiments":
        hits = [
            r
            for r in reversed(pack["rows"])
            if all(t in " ".join(r.values()).lower() for t in query.split())
        ]
    elif name == "list_sources":
        hits = [
            dict(source=k, **v)
            for k, v in catalog(pack).items()
            if query in str(v).lower()
        ]
    elif name == "search_sources":
        hits = [
            (k, i + 1, line)
            for k, s in pack["sources"].items()
            for i, line in enumerate(s["lines"])
            if query in line.lower()
        ]
    elif name == "compare_metrics":
        subset = (
            {k.strip() for k in args["sources"].split(",")}
            if args.get("sources")
            else set(pack["sources"])
        )
        if not query.strip() or not subset <= set(pack["sources"]):
            raise ValueError
        hits = [
            (k, s["exp_id"], i, line)
            for k, s in pack["sources"].items()
            if k in subset and s["file"].endswith(".json") and "samples" not in s
            for i, line in enumerate(s["lines"], 1)
            if all(q in line.lower() for q in query.split())
        ]
    elif name == "read_source":
        s = pack["sources"][args["source"]]
        hits = list(enumerate(s["lines"], 1))
    else:
        raise ValueError
    out = []
    for x in hits[offset : offset + 50]:
        if out and len(json.dumps(out + [x], ensure_ascii=False)) > 9500:
            break
        out.append(x)
    return dict(
        hits=out,
        total=len(hits),
        next_offset=offset + len(out) if offset + len(out) < len(hits) else None,
    )


def serve(folder):
    pack = read(folder / "evidence.json")
    tools = []
    for name, (desc, req, opt) in TOOLS.items():
        props = {
            k: dict(type="integer" if k == "offset" else "string") for k in req + opt
        }
        tools.append(
            dict(
                name=name,
                description=desc,
                annotations=dict(
                    readOnlyHint=True, destructiveHint=False, openWorldHint=False
                ),
                inputSchema=dict(
                    type="object",
                    properties=props,
                    required=req,
                    additionalProperties=False,
                ),
            )
        )
    used = calls = 0
    warned = False
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        method = msg.get("method")
        reply = dict(jsonrpc="2.0", id=msg["id"])
        params = msg.get("params", {})
        if method == "initialize":
            reply["result"] = dict(
                protocolVersion=params["protocolVersion"],
                serverInfo=dict(name="evidence", version="1"),
                capabilities=dict(tools={}),
            )
        elif method == "tools/list":
            reply["result"] = dict(tools=tools)
        elif method == "tools/call":
            name = params["name"]
            args = params.get("arguments", {})
            calls += 1
            try:
                _, req, opt = TOOLS[name]
                over = calls > pack.get("call_limit", 36) or used >= pack.get(
                    "read_bytes", 144000
                )
                if over and not pack.get("soft_budget"):
                    raise OverflowError
                if not set(req) <= set(args) <= set(req + opt):
                    raise ValueError
                value = lookup(pack, name, args)
                if over and not warned:
                    value["notice"] = (
                        "Estimated read budget reached. Continue as needed. Prefer targeted queries or compare_metrics."
                    )
                    warned = True
                text = json.dumps(value, ensure_ascii=False)
                used += len(text.encode())
                with (folder / "reads.jsonl").open("a") as out:
                    print(
                        json.dumps(
                            dict(
                                tool=name,
                                source=args.get("source"),
                                check=(
                                    {
                                        k: value["hits"][0][k]
                                        for k in (
                                            "arms",
                                            "split",
                                            "metric",
                                            "n_items",
                                            "seeds",
                                            "delta",
                                            "item_percentile_95",
                                        )
                                    }
                                    if name == "paired_statistics"
                                    else None
                                ),
                                hits=len(value["hits"]),
                                size=len(text.encode()),
                            )
                        ),
                        file=out,
                    )
                error = False
            except OverflowError:
                error = True
                text = "Scoped read budget exhausted."
            except (KeyError, AttributeError, IndexError, ValueError, TypeError):
                error = True
                text = "Invalid arguments, unavailable source or mismatched comparison. Check list_sources, split, metric and seeds."
            reply["result"] = dict(
                isError=error, content=[dict(type="text", text=text)]
            )
        elif method == "ping":
            reply["result"] = {}
        else:
            reply["error"] = dict(code=-32601, message="Unsupported")
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    serve(Path(sys.argv[1]))
