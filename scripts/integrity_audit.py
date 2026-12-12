#!/usr/bin/env python3
"""4-Pillar CoE Integrity Audit Engine for Auto Research v2.0 (ScientistTwo-inspired).

Verifies that a research project's manuscript (LaTeX `.tex` or technical monograph `.md`) and repository pass:
  I1. Score Verification       : Logged provenance in EXPERIMENTS.tsv + optional reproduction command check
  I2. Specification Compliance : Cryptographic SHA256 check on EVAL_PROTOCOL.lock.json (no evaluator tampering)
  I3. Reference Verification   : Zero undefined `\\cite{}` keys + live arXiv / CrossRef verification of citations
  I4. Method-Code Alignment    : Verified equation/hyperparameter -> `src/<file>:<line>` mapping check

Writes `<project_dir>/runs/integrity_audit_report.json` (read by `hooks/stop_goal_gate.py`).
"""

from __future__ import annotations

import argparse
import math
import datetime as dt
import difflib
import json
import os
import re
import socket
import subprocess
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

HUB_ROOT = Path(os.environ.get("AUTO_RESEARCH_HOME") or Path(__file__).resolve().parents[1]).resolve()
sys.path.insert(0, str(HUB_ROOT / "scripts"))
from ar_config import control_path, get_runtime_profile, project_path  # noqa: E402
from research_state import evidence, read, save, GOAL
from lock_eval_protocol import LOCK_FILENAME, verify_lock_data  # noqa: E402
from log_experiment import parse_ledger  # noqa: E402


def build_http_opener() -> urllib.request.OpenerDirector:
    profile = get_runtime_profile()
    for port in (profile.mihomo_proxy_port, profile.fallback_tunnel_port):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                px = f"http://127.0.0.1:{port}"
                return urllib.request.build_opener(urllib.request.ProxyHandler({"http": px, "https": px}))
        except OSError:
            continue
    return urllib.request.build_opener()


def parse_bibtex_entries(bib_text: str) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    for m in re.finditer(r"@(\w+)\s*\{\s*([^,\s]+)\s*,([^@]*)", bib_text, re.S):
        etype = m.group(1).lower()
        if etype in ("comment", "string", "preamble"):
            continue
        key = m.group(2).strip()
        body = m.group(3)
        fields: dict[str, str] = {"key": key, "type": etype}
        for fm in re.finditer(r"(\w+)\s*=\s*(\{(?:[^{}]|\{[^{}]*\})*\}|\"[^\"]*\"|\d+)", body, re.S):
            fk = fm.group(1).lower()
            fv = fm.group(2).strip()
            if (fv.startswith("{") and fv.endswith("}")) or (fv.startswith('"') and fv.endswith('"')):
                fv = fv[1:-1]
            fv = re.sub(r"[{}]", "", " ".join(fv.split()))
            fields[fk] = fv
        entries.append(fields)
    return entries


def normalize_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


def verify_arxiv_id_online(opener: urllib.request.OpenerDirector, arxiv_id: str) -> tuple[bool, str]:
    clean_id = re.sub(r"^arxiv:", "", arxiv_id.strip(), flags=re.I)
    clean_id = re.sub(r"v\d+$", "", clean_id)
    url = f"http://export.arxiv.org/api/query?id_list={urllib.parse.quote(clean_id)}"
    req = urllib.request.Request(url, headers={"User-Agent": "AutoResearch-CoE-Auditor/2.0"})
    with opener.open(req, timeout=10) as resp:
        xml_raw = resp.read().decode("utf-8", errors="replace")
    root = ET.fromstring(xml_raw)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    entry = root.find("a:entry", ns)
    if entry is None:
        return False, "No Atom entry returned"
    title_el = entry.find("a:title", ns)
    id_el = entry.find("a:id", ns)
    title = " ".join((title_el.text or "").split()) if title_el is not None else ""
    if not title or title.lower() == "error" or (id_el is not None and not (id_el.text or "").strip()):
        return False, "arXiv ID does not exist"
    return True, title


def verify_title_crossref_online(opener: urllib.request.OpenerDirector, title: str) -> tuple[bool, str]:
    q = urllib.parse.quote(title)
    url = f"https://api.crossref.org/works?query.bibliographic={q}&rows=3"
    req = urllib.request.Request(url, headers={"User-Agent": "AutoResearch-CoE-Auditor/2.0"})
    with opener.open(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    items = ((data.get("message") or {}).get("items")) or []
    norm_q = normalize_title(title)
    best_ratio = 0.0
    best_hit = ""
    for it in items:
        cand_list = it.get("title") or []
        if not cand_list:
            continue
        cand = str(cand_list[0])
        ratio = difflib.SequenceMatcher(None, norm_q, normalize_title(cand)).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_hit = cand
    if best_ratio >= 0.78:
        return True, f"CrossRef match ({best_ratio:.2f}): {best_hit[:80]}"
    # Fallback check on arXiv title search for preprints without CrossRef DOIs
    quoted_title = urllib.parse.quote(f'"{title}"')
    ax_url = f"http://export.arxiv.org/api/query?search_query=ti:{quoted_title}&max_results=3"
    req2 = urllib.request.Request(ax_url, headers={"User-Agent": "AutoResearch-CoE-Auditor/2.0"})
    with opener.open(req2, timeout=10) as resp2:
        root = ET.fromstring(resp2.read().decode("utf-8", errors="replace"))
    ns = {"a": "http://www.w3.org/2005/Atom"}
    for ent in root.findall("a:entry", ns):
        tel = ent.find("a:title", ns)
        cand = " ".join((tel.text or "").split()) if tel is not None else ""
        ratio = difflib.SequenceMatcher(None, norm_q, normalize_title(cand)).ratio()
        if ratio >= 0.78:
            return True, f"arXiv title match ({ratio:.2f}): {cand[:80]}"
    return False, f"No matching publication found (closest CrossRef similarity={best_ratio:.2f}: {best_hit[:60]})"


def audit_i1_scores(proj_dir: Path, repro_cmd: str | None, strict_clean_git: bool) -> dict[str, Any]:
    issues: list[str] = []
    warnings: list[str] = []
    tsv_path = proj_dir / "EXPERIMENTS.tsv"
    hdr, rows = parse_ledger(tsv_path)
    if not rows:
        issues.append("`EXPERIMENTS.tsv` has zero recorded trials.")
    else:
        winners = [r for r in rows if r.get("decision") in ("keep", "good")]
        baselines = [r for r in rows if r.get("decision") == "baseline" or "baseline" in r.get("exp_id", "").lower()]
        if not baselines:
            warnings.append("No explicit `baseline` row detected in `EXPERIMENTS.tsv`.")
        if not winners:
            issues.append("No `keep` or `good` winning experiments recorded in `EXPERIMENTS.tsv`.")
        dirty_winners = [r.get("exp_id", "?") for r in winners if "-dirty" in r.get("git_sha", "")]
        if dirty_winners:
            msg = f"{len(dirty_winners)} winning row(s) logged with `-dirty` git SHA (latest: {dirty_winners[-3:]})"
            if strict_clean_git:
                issues.append(msg)
            else:
                warnings.append(msg)

    repro_ran = False
    if repro_cmd:
        repro_ran = True
        r = subprocess.run(repro_cmd, shell=True, cwd=str(proj_dir), capture_output=True, text=True,
                           env=get_runtime_profile().build_isolated_env())
        if r.returncode != 0:
            issues.append(f"Reproduction command failed (rc={r.returncode}): {(r.stderr or r.stdout)[-400:]}")

    return {
        "passed": len(issues) == 0,
        "total_logged_trials": len(rows),
        "repro_command_executed": repro_ran,
        "issues": issues,
        "warnings": warnings,
    }


def audit_i2_spec(proj_dir: Path, require_lock: bool) -> dict[str, Any]:
    issues: list[str] = []
    lock_path = project_path(proj_dir / LOCK_FILENAME)
    if lock_path.is_file():
        lock_data = json.loads(lock_path.read_text(encoding="utf-8"))
        if require_lock and lock_data.get("active", True) is not True:
            issues.append("Evaluation lock is inactive.")
        ok, lock_issues = verify_lock_data(proj_dir, lock_data)
        if not lock_data.get("active") or not lock_data.get("locked_files"):
            issues.append("Required lock must be active and non-empty")
        if not ok:
            issues.extend(lock_issues)
    elif require_lock:
        issues.append(f"`{LOCK_FILENAME}` is missing (`--require-eval-lock` enabled).")

    return {
        "passed": len(issues) == 0,
        "eval_lock_present": lock_path.is_file(),
        "issues": issues,
    }


def audit_i3_references(proj_dir: Path, manuscripts: list[Path], online: bool, max_online: int) -> dict[str, Any]:
    issues: list[str] = []
    warnings: list[str] = []
    bib_files = sorted(set(list(proj_dir.glob("*.bib")) + list(proj_dir.glob("paper/**/*.bib")) + list(proj_dir.glob("docs/**/*.bib"))))
    bib_entries: dict[str, dict[str, str]] = {}
    for bf in bib_files:
        for ent in parse_bibtex_entries(project_path(bf).read_text(encoding="utf-8", errors="replace")):
            bib_entries[ent["key"]] = ent

    cited_keys: set[str] = set()
    inline_arxiv_ids: set[str] = set()
    for mp in manuscripts:
        mp = project_path(mp)
        if not mp.is_file():
            issues.append(f"Manuscript not found: {mp}")
            continue
        txt = mp.read_text(encoding="utf-8", errors="replace")
        if mp.suffix == ".tex":
            for cm in re.finditer(r"\\cite[a-zA-Z*]*\{([^}]+)\}", txt):
                for k in cm.group(1).split(","):
                    if k.strip():
                        cited_keys.add(k.strip())
        for am in re.finditer(r"\barXiv:(\d{4}\.\d{4,5})(?:v\d+)?\b", txt, re.I):
            inline_arxiv_ids.add(am.group(1))

    if cited_keys:
        missing_bib = sorted(k for k in cited_keys if k not in bib_entries)
        if missing_bib:
            issues.append(f"Undefined BibTeX citation keys in LaTeX: {missing_bib}")

    attempted = 0
    total = len(cited_keys or set(bib_entries)) + len(inline_arxiv_ids)
    verified_count = 0
    if online:
        opener = build_http_opener()
        # 1. Verify BibTeX entries (prioritize cited keys if any, else all bib entries)
        target_keys = sorted(cited_keys & set(bib_entries.keys())) if cited_keys else sorted(bib_entries.keys())
        for k in target_keys[:max_online]:
            attempted += 1
            ent = bib_entries[k]
            ax_match = re.search(r"(\d{4}\.\d{4,5})", ent.get("eprint", "") + " " + ent.get("journal", "") + " " + ent.get("url", ""))
            try:
                if ax_match:
                    ok, detail = verify_arxiv_id_online(opener, ax_match.group(1))
                    if not ok:
                        issues.append(f"Hallucinated/invalid arXiv ID in BibTeX `{k}` ({ax_match.group(1)}): {detail}")
                    else:
                        verified_count += 1
                elif ent.get("title"):
                    ok, detail = verify_title_crossref_online(opener, ent["title"])
                    if not ok:
                        issues.append(f"Unverified BibTeX reference `{k}` ('{ent['title'][:70]}'): {detail}")
                    else:
                        verified_count += 1
            except Exception as exc:
                warnings.append(f"Network timeout verifying BibTeX `{k}`: {exc}")

        # 2. Verify inline `arXiv:XXXX.XXXXX` citations in Markdown/LaTeX
        for aid in sorted(inline_arxiv_ids)[:max_online]:
            attempted += 1
            # Skip synthetic future benchmark IDs (>2604 if local clock is future-shifted? No, query live arXiv!)
            try:
                ok, detail = verify_arxiv_id_online(opener, aid)
                if not ok:
                    issues.append(f"Unverified inline citation `arXiv:{aid}`: {detail}")
                else:
                    verified_count += 1
            except Exception as exc:
                warnings.append(f"Network timeout verifying `arXiv:{aid}`: {exc}")

    return {
        "passed": len(issues) == 0,
        "bib_files_count": len(bib_files),
        "bib_entries_count": len(bib_entries),
        "cited_tex_keys_count": len(cited_keys),
        "inline_arxiv_ids_count": len(inline_arxiv_ids),
        "online_verified_count": verified_count,
        "online_attempted": attempted,
        "total_targets": total,
        "pending": total - verified_count,
        "issues": issues,
        "warnings": warnings,
    }


def audit_i4_method_code(proj_dir: Path, require_alignment_file: bool) -> dict[str, Any]:
    issues: list[str] = []
    warnings: list[str] = []
    align_path = project_path(proj_dir / "runs" / "method_code_alignment.json")
    checked_mappings = 0
    if not align_path.is_file():
        msg = f"`{align_path}` not found (generate via `astra_review` / `paper-orchestra` skill)."
        if require_alignment_file:
            issues.append(msg)
        else:
            warnings.append(msg)
        return {"passed": len(issues) == 0, "alignment_file_present": False, "checked_mappings": 0, "issues": issues, "warnings": warnings}

    data = json.loads(align_path.read_text(encoding="utf-8"))
    if not data.get("mappings"):
        issues.append("Empty method-code mappings")
    if data.get("aligned") is not True or data.get("discrepancies"):
        issues.append(f"`method_code_alignment.json` reports unresolved discrepancies: {data.get('discrepancies')}")
    for mp in data.get("mappings") or []:
        rel = str(mp.get("file") or "")
        fp = project_path(proj_dir / rel)
        if not rel or not fp.is_file():
            issues.append(f"Method-code mapping references non-existent file `{rel}` for claim `{mp.get('claim')}`")
            continue
        total_lines = len(fp.read_text(encoding="utf-8", errors="replace").splitlines())
        s_ln = int(mp.get("start_line") or 1)
        e_ln = int(mp.get("end_line") or s_ln)
        if s_ln < 1 or e_ln > total_lines or s_ln > e_ln:
            issues.append(f"Method-code mapping line range {rel}:{s_ln}-{e_ln} out of bounds (file has {total_lines} lines)")
        else:
            checked_mappings += 1
    if require_alignment_file and not checked_mappings:
        issues.append("No valid method-to-code mapping found.")

    return {
        "passed": len(issues) == 0,
        "alignment_file_present": True,
        "checked_mappings": checked_mappings,
        "issues": issues,
        "warnings": warnings,
    }


def discover_manuscripts(proj_dir: Path, explicit: list[str] | None) -> list[Path]:
    if explicit:
        out = []
        for raw in explicit:
            p = Path(raw)
            out.append(p.resolve() if p.is_absolute() else (proj_dir / p).resolve())
        return out
    cands = sorted(list(proj_dir.glob("paper/**/*.tex")) + list(proj_dir.glob("docs/*.md")))
    return cands


def main() -> int:
    p = argparse.ArgumentParser(description="Run 4-Pillar CoE Integrity Audit on an Auto Research project")
    p.add_argument("--project-dir", default=".", help="Project root directory")
    p.add_argument("--manuscript", nargs="*", default=None, help="Manuscript .tex or .md paths (auto-discovered if omitted)")
    p.add_argument("--repro-cmd", default=None, help="Optional reproduction command to re-verify reported scores (I1)")
    p.add_argument("--strict-clean-git", action="store_true", help="Fail I1 if winning experiments had -dirty git SHAs")
    p.add_argument("--require-eval-lock", action="store_true", help="Fail I2 if EVAL_PROTOCOL.lock.json is missing")
    p.add_argument("--require-alignment-file", action="store_true", help="Fail I4 if runs/method_code_alignment.json is missing")
    p.add_argument("--online", action="store_true", help="Verify BibTeX & arXiv citations live via arXiv/CrossRef APIs (I3)")
    p.add_argument("--max-online", type=int, default=40, help="Max citations to query online per run (default: 40)")
    p.add_argument("--output", default=None, help="Output JSON report path (default: <project_dir>/runs/integrity_audit_report.json)")
    args = p.parse_args()

    proj_dir = project_path(args.project_dir)
    out_path = project_path(args.output or (proj_dir / "runs" / "integrity_audit_report.json"), write=True)
    manuscripts = discover_manuscripts(proj_dir, args.manuscript)

    goal = read(control_path(proj_dir, GOAL), {})
    gates = goal.get("quality_gates", {})
    before = evidence(proj_dir, args.manuscript)
    i1 = audit_i1_scores(proj_dir, args.repro_cmd, args.strict_clean_git)
    # Reproduction must match a pre-registered metric, not just exit successfully.
    checks = goal.get("reproduction_metrics", [])
    for spec in checks:
        try:
            actual = float(read(project_path(proj_dir / spec["file"]))[spec["key"]])
            expected = float(spec["expected"])
            tolerance = float(spec["atol"])
            if not all(map(math.isfinite, (actual, expected, tolerance))) or not abs(actual-expected) <= tolerance:
                i1["issues"].append(f"Metric outside tolerance: {spec['key']}")
        except (TypeError, OSError, KeyError, ValueError) as exc:
            i1["issues"].append(f"Invalid reproduction evidence: {exc}")
    i1["passed"] = not i1["issues"]
    i2 = audit_i2_spec(proj_dir, args.require_eval_lock or gates.get("require_eval_lock_verify", False))
    i3 = audit_i3_references(proj_dir, manuscripts, args.online, args.max_online)
    i4 = audit_i4_method_code(proj_dir, args.require_alignment_file)

    coverage = {
        "reproduction": ("failed" if not i1["passed"] else "not_run" if not args.repro_cmd
                         else "verified" if checks else "unverified"),
        "online": ("failed" if not i3["passed"] else "not_applicable" if not i3["total_targets"]
                   else "not_run" if not args.online else "unverified" if i3["pending"] else "verified"),
        "alignment": ("failed" if not i4["passed"] else "verified" if i4["checked_mappings"] else "not_run"),
        "eval_lock": "failed" if not i2["passed"] else "verified" if i2["eval_lock_present"] else "not_run",
    }
    after = evidence(proj_dir, args.manuscript)
    missing = [k for k,v in coverage.items() if gates.get("require_" + k) and v != "verified"]
    if before != after:
        missing.append("evidence changed during audit")
    missing.extend(f for f in goal.get("evidence_files", []) if not (proj_dir / f).is_file())
    overall_passed = not missing and all(i["passed"] for i in (i1,i2,i3,i4))
    report = {
        "schema_version": "2.1",
        "explicit_manuscripts": args.manuscript,
        "evidence": after,
        "coverage": coverage,
        "missing": missing,
        "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
        "project_dir": str(proj_dir),
        "manuscripts_checked": [str(m) for m in manuscripts],
        "passed": overall_passed,
        "pillars": {
            "I1_score_verification": i1,
            "I2_specification_compliance": i2,
            "I3_reference_verification": i3,
            "I4_method_code_alignment": i4,
        },
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    save(out_path, report)
    if missing:
        print("Unverified:", missing)

    print(f"=== CoE 4-Pillar Integrity Audit ({'PASSED' if overall_passed else 'FAILED'}) ===")
    for name, res in report["pillars"].items():
        tag = "PASS" if res["passed"] else "FAIL"
        print(f"  [{tag}] {name}")
        for iss in res.get("issues") or []:
            print(f"         ! {iss}")
        for wrn in res.get("warnings") or []:
            print(f"         ~ {wrn}")
    print(f"Report written to: {out_path}")
    return 0 if overall_passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
