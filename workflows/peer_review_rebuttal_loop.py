import json
import os
import sys
from pathlib import Path

project = Path(args.get("project_dir") or (WORKSPACES[0] if WORKSPACES else "."))
# The Antigravity workflow interpreter can omit __file__.
if os.environ.get("AUTO_RESEARCH_HOME"):
    hub = Path(os.environ["AUTO_RESEARCH_HOME"]).resolve()
elif "__file__" in globals():
    hub = Path(__file__).resolve().parents[1]
else:
    hub = project.resolve().parents[1]
sys.path.insert(0, str(hub / "scripts"))
from review_evidence import peer
print(json.dumps(peer(project, args), ensure_ascii=False, indent=2))
