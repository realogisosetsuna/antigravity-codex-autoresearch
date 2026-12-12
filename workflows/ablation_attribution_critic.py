import json
import sys
from pathlib import Path

project = Path(args.get("project_dir") or WORKSPACES[0]).resolve()
hub = Path(__file__).resolve().parents[1] if "__file__" in globals() else project.parents[1]
sys.path.insert(0, str(hub / "scripts"))
from review_evidence import attribution
print(json.dumps(attribution(project, args["claims"]), ensure_ascii=False, indent=2))
