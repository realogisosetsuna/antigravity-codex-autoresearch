#!/usr/bin/env python3
"""Manage cryptographic immutability locks on evaluation scripts & split manifests (CoE Audit I2).

Prevents reward-hacking / evaluator-drift across autonomous research iterations by recording SHA256
checksums of canonical evaluation scripts and dataset split manifests in `<project_dir>/EVAL_PROTOCOL.lock.json`,
which is enforced both pre-execution by `hooks/pre_tool_guard.py` and post-hoc by `scripts/integrity_audit.py`.
"""

from __future__ import annotations

import argparse
from research_state import save
import datetime as dt
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from ar_config import project_path

LOCK_FILENAME = "EVAL_PROTOCOL.lock.json"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def normalize_rel_or_abs(target: Path, project_dir: Path) -> str:
    res = target.resolve(strict=False)
    proj_res = project_dir.resolve(strict=False)
    try:
        return str(res.relative_to(proj_res))
    except ValueError:
        return str(res)


def resolve_locked_path(entry_key: str, project_dir: Path) -> Path:
    p = Path(entry_key)
    if p.is_absolute():
        return p
    return (project_dir / p).resolve(strict=False)


def verify_lock_data(project_dir: Path, lock_data: dict[str, Any]) -> tuple[bool, list[str]]:
    issues: list[str] = []
    if not isinstance(lock_data, dict):
        return False, ["Expected an evaluation lock object."]
    locked_files: dict[str, str] = lock_data.get("locked_files") or {}
    if not isinstance(locked_files, dict) or not locked_files:
        return False, ["No evaluation files are locked."]
    for key, expected_sha in sorted(locked_files.items()):
        try:
            fp = project_path(resolve_locked_path(key, project_dir))
        except ValueError as exc:
            issues.append(str(exc))
            continue
        if not fp.is_file():
            issues.append(f"MISSING locked evaluation file: `{key}` ({fp})")
            continue
        if not isinstance(expected_sha, str) or len(expected_sha) != 64:
            issues.append(f"Invalid SHA-256 digest for {key}")
            continue
        actual_sha = sha256_file(fp)
        if actual_sha != expected_sha:
            issues.append(
                f"TAMPERED/DRIFTED locked evaluation file: `{key}` "
                f"(expected sha256={expected_sha[:12]}..., got {actual_sha[:12]}...)"
            )
    return (len(issues) == 0), issues


def cmd_lock(args: argparse.Namespace) -> int:
    proj_dir = project_path(args.project_dir)
    if not proj_dir.is_dir():
        print(f"Error: project directory not found: {proj_dir}", file=sys.stderr)
        return 1

    lock_path = project_path(proj_dir / LOCK_FILENAME, write=True)
    existing: dict[str, Any] = {}
    if lock_path.is_file():
        try:
            existing = json.loads(lock_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"Cannot read existing lock: {exc}", file=sys.stderr)
            return 1

    locked_files: dict[str, str] = dict(existing.get("locked_files") or {})
    for raw_f in args.files or []:
        p = Path(raw_f).expanduser()
        if not p.is_absolute():
            p = (proj_dir / p).resolve()
        else:
            p = p.resolve()
        p = project_path(p)
        if not p.is_file():
            print(f"Error: cannot lock non-existent file `{raw_f}` ({p})", file=sys.stderr)
            return 1
        key = normalize_rel_or_abs(p, proj_dir)
        locked_files[key] = sha256_file(p)

    if not locked_files and not existing:
        print("Specify evaluation scripts or split manifests with --files.", file=sys.stderr)
        return 1

    payload: dict[str, Any] = {
        **existing,
        "schema_version": existing.get("schema_version", "2.0"),
        "active": bool(locked_files) and not args.inactive,
        "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "subset_eval_cmd": args.subset_cmd if args.subset_cmd is not None else existing.get("subset_eval_cmd", ""),
        "full_eval_cmd": args.full_cmd if args.full_cmd is not None else existing.get("full_eval_cmd", ""),
        "primary_metrics": args.primary_metrics or existing.get("primary_metrics") or [],
        "guardrail_metrics": args.guardrail_metrics or existing.get("guardrail_metrics") or [],
        "locked_files": locked_files,
        "notes": args.notes if args.notes is not None else existing.get("notes", ""),
    }
    save(lock_path, payload)
    print(f"Locked {len(locked_files)} evaluation file(s) -> {lock_path} (active={payload['active']})")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    proj_dir = project_path(args.project_dir)
    lock_path = project_path(proj_dir / LOCK_FILENAME)
    if not lock_path.is_file():
        out = {"ok": not args.require_present, "present": False, "active": False, "issues": []}
        if args.require_present:
            out["issues"] = [f"`{LOCK_FILENAME}` not found in {proj_dir}"]
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(f"[{'FAIL' if args.require_present else 'SKIP'}] No {LOCK_FILENAME} in {proj_dir}")
        return 2 if args.require_present else 0

    lock_data = json.loads(lock_path.read_text(encoding="utf-8"))
    ok, issues = verify_lock_data(proj_dir, lock_data)
    if args.require_present and (not lock_data.get("active") or not lock_data.get("locked_files")):
        ok = False
        issues.append("Required lock must be active and non-empty")
    res = {
        "ok": ok,
        "present": True,
        "active": bool(lock_data.get("active", True)),
        "locked_count": len(lock_data.get("locked_files") or {}),
        "issues": issues,
    }
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        if ok:
            print(f"[ OK ] Evaluation protocol lock intact ({res['locked_count']} file(s) verified in {lock_path})")
        else:
            print(f"[FAIL] Evaluation protocol lock violation in {lock_path}:", file=sys.stderr)
            for iss in issues:
                print(f"  - {iss}", file=sys.stderr)
    return 0 if ok else 2


def main() -> int:
    p = argparse.ArgumentParser(description="Lock and verify immutable evaluation scripts & split manifests")
    sub = p.add_subparsers(dest="subcmd", required=True)

    s_lk = sub.add_parser("lock", help="Create or update EVAL_PROTOCOL.lock.json with SHA256 hashes")
    s_lk.add_argument("--project-dir", default=".", help="Project root directory")
    s_lk.add_argument("--files", nargs="*", default=[], help="Evaluation scripts or split manifest files to hash & lock")
    s_lk.add_argument("--subset-cmd", default=None, help="Canonical fast subset evaluation command")
    s_lk.add_argument("--full-cmd", default=None, help="Canonical full-benchmark evaluation command")
    s_lk.add_argument("--primary-metrics", nargs="*", default=None, help="Primary optimization metrics")
    s_lk.add_argument("--guardrail-metrics", nargs="*", default=None, help="Mandatory non-regression guardrail metrics")
    s_lk.add_argument("--inactive", action="store_true", help="Record hashes without activating PreToolUse write block yet")
    s_lk.add_argument("--notes", default=None, help="Protocol notes")
    s_lk.set_defaults(func=cmd_lock)

    s_vf = sub.add_parser("verify", help="Verify SHA256 integrity of all locked evaluation files")
    s_vf.add_argument("--project-dir", default=".", help="Project root directory")
    s_vf.add_argument("--require-present", action="store_true", help="Fail if EVAL_PROTOCOL.lock.json is missing")
    s_vf.add_argument("--json", action="store_true", help="Emit JSON report")
    s_vf.set_defaults(func=cmd_verify)

    args = p.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
