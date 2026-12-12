#!/usr/bin/env python3
"""Install an event-driven, per-project ledger watch on user systemd. No clock or GPU jobs."""
import argparse
from pathlib import Path
import subprocess
import sys
from research_state import GOAL, LEDGER, HUB_ROOT, atomic, digest, read


def units(p):
    name = "auto-research-ledger-" + digest(str(p))[:16]
    executable = Path(sys.executable).resolve()
    command = HUB_ROOT / "scripts/research_cycle.py"
    if any(
        any(c.isspace() or c in "%\"'\\$" for c in str(item))
        for item in (p, executable, command)
    ):
        raise ValueError("unsupported unit path")
    return {
        name
        + ".service": f"""[Unit]
Description=Analyze new research evidence ({name})
[Service]
Type=oneshot
UMask=0077
ExecStart={executable} {command} --project-dir {p} --event
StandardOutput=null
""",
        name
        + ".path": f"""[Unit]
Description=Watch the research ledger ({name})
[Path]
PathChanged={p/LEDGER}
[Install]
WantedBy=default.target
""",
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project-dir", type=Path, required=True)
    ap.add_argument("--install", action="store_true")
    a = ap.parse_args()
    p = a.project_dir.resolve()
    spec = units(p)
    name = next(n for n in spec if n.endswith(".path"))
    print(name)
    if a.install:
        g = read(p / GOAL)
        if not (
            g.get("conversation_id")
            and g.get("codex_collaboration")
            and g.get("active")
            and not g.get("completed")
        ):
            ap.error("active bound project required")
        root = Path.home() / ".config/systemd/user"
        for n, content in spec.items():
            file = root / n
            if file.exists() and file.read_text() != content:
                raise ValueError("unit already exists with other settings")
            atomic(file, content)
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "--user", "enable", "--now", name], check=True)
