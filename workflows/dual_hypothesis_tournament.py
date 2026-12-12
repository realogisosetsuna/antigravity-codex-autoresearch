"""Use args.generate=false for a read-only scheduling preview."""
import json
import sys
from pathlib import Path

project = Path(args.get("project_dir") or WORKSPACES[0]).resolve()
hub = Path(__file__).resolve().parents[1] if "__file__" in globals() else project.parents[1]
sys.path.insert(0, str(hub / "scripts"))
from hypothesis_ctl import workflow

print(json.dumps(workflow(project, args.get("generate", True)), ensure_ascii=False, indent=2))
