#!/usr/bin/env bash
set -euo pipefail

SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
HUB_ROOT="$(cd -- "$(dirname -- "${SCRIPT_PATH}")" && pwd)"
PYTHON_BIN="${PYTHON_BIN:-$(command -v /usr/bin/python3 || command -v python3)}"

# 0. Auto-provision `config/cluster.local.json` for shared-account isolated HPC if not yet created
if [[ ! -f "${HUB_ROOT}/config/cluster.local.json" ]] && [[ -f "${HUB_ROOT}/config/cluster.shared_hpc.example.json" ]]; then
  PARENT_DIR="$(dirname "${HUB_ROOT}")"
  if [[ -d "${PARENT_DIR}/.isolated-agy" ]] || [[ -x "${PARENT_DIR}/bin/hpcuser-agy" ]]; then
    PARENT_DIR="${PARENT_DIR}" HUB_ROOT="${HUB_ROOT}" "${PYTHON_BIN}" - <<'PY'
import json, os, socket
from pathlib import Path

hub = Path(os.environ["HUB_ROOT"])
ws = Path(os.environ["PARENT_DIR"]).resolve()
owner = ws.name
host = socket.gethostname().split(".")[0] or "login01"
acct = os.environ.get("USER") or "researcher"

tpl = json.loads((hub / "config" / "cluster.shared_hpc.example.json").read_text(encoding="utf-8"))
raw = json.dumps(tpl, ensure_ascii=False)
raw = raw.replace("/DEMOFS/sharedpool/labgroup/labacct6/hpcuser", str(ws))
cfg = json.loads(raw)
cfg["isolation"]["owner_tag"] = owner
cfg["isolation"]["tmux_socket_name"] = f"{owner}_ar"
cfg["scheduler"]["job_name_prefix"] = f"{owner}_ar_"
if host not in cfg["nodes"]:
    cfg["nodes"][host] = {
        "ip": "127.0.0.1",
        "role": "login_orchestrator",
        "user": acct,
        "home": str(ws),
        "disks": [str(ws), "/var/tmp", "/dev/shm"],
    }
dst = hub / "config" / "cluster.local.json"
dst.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
os.chmod(dst, 0o600)
print(f"[ OK ] Generated isolated HPC topology config -> {dst}")
PY
  fi
fi

eval "$(AUTO_RESEARCH_HOME="${HUB_ROOT}" "${PYTHON_BIN}" "${HUB_ROOT}/scripts/ar_config.py" --print-shell-env)"

echo "=== Bootstrapping Auto Research Hub at: ${HUB_ROOT} ==="
echo "  Isolated mode : ${AR_ISOLATED_MODE} (owner=${AR_OWNER_TAG})"
echo "  Workspace root: ${AR_WORKSPACE_ROOT}"
echo "  Isolated HOME : ${AR_AGY_HOME}"
echo "  Bin directory : ${AR_PERSONAL_BIN_DIR}"
echo "  Codex HOME    : ${AR_CODEX_HOME}"

umask 077
mkdir -p \
  "${HUB_ROOT}/logs/astra_calls" \
  "${HUB_ROOT}/projects" \
  "${AR_ISOLATED_TMP_DIR}" \
  "${AR_PERSONAL_BIN_DIR}" \
  "${AR_CODEX_HOME}" \
  "${AR_AGY_HOME}/.agents" \
  "${AR_AGY_HOME}/.gemini/config" \
  "${AR_WORKSPACE_ROOT}/.agents"

chmod +x "${HUB_ROOT}/install.sh" \
         "${HUB_ROOT}/bin/agy-research" \
         "${HUB_ROOT}/mcp/codex_astra_mcp.py" \
         "${HUB_ROOT}/hooks/pre_tool_guard.py" \
         "${HUB_ROOT}/hooks/stop_goal_gate.py" \
         "${HUB_ROOT}/proxy/setup_local_mihomo.py" \
         "${HUB_ROOT}/scripts/ar_config.py" \
         "${HUB_ROOT}/scripts/cluster_ctl.py" \
         "${HUB_ROOT}/scripts/hypothesis_ctl.py" \
         "${HUB_ROOT}/scripts/init_experiment.sh" \
         "${HUB_ROOT}/scripts/integrity_audit.py" \
         "${HUB_ROOT}/scripts/lock_eval_protocol.py" \
         "${HUB_ROOT}/scripts/log_experiment.py" \
         "${HUB_ROOT}/scripts/migrate_v3.py" \
         "${HUB_ROOT}/scripts/session_handoff.py" \
         "${HUB_ROOT}/scripts/sync_plugin.sh" \
         "${HUB_ROOT}/scripts/self_check.py"

# 1. Symlink launcher & safe Codex profiles strictly inside isolated dirs (NEVER shared $HOME)
ln -sfn "${HUB_ROOT}/bin/agy-research" "${AR_PERSONAL_BIN_DIR}/agy-research"
if [[ "${AR_ISOLATED_MODE}" == "1" ]]; then
  ln -sfn "${HUB_ROOT}/bin/agy-research" "${AR_PERSONAL_BIN_DIR}/${AR_OWNER_TAG}-agy-research"
fi
ln -sfn "${HUB_ROOT}/codex_profiles/astra-ro.toml" "${AR_CODEX_HOME}/astra-ro.config.toml"
ln -sfn "${HUB_ROOT}/codex_profiles/astra-code.toml" "${AR_CODEX_HOME}/astra-code.config.toml"

# Optional named context profiles. Never replace a local customization.
for size in 272 512 872; do
  name="astra-${size}k"
  profile="${AR_CODEX_HOME}/${name}.config.toml"
  if [[ ! -e "$profile" && ! -L "$profile" ]]; then
    mkdir -p "$(dirname "$profile")"
    ln -s "$HUB_ROOT/codex_profiles/$name.toml" "$profile"
  fi
done

# 2. Bootstrap private `mihomo` binary into isolated bin dir if available
if [[ ! -x "${AR_PERSONAL_BIN_DIR}/mihomo" ]] && [[ "$(uname -m)" == "x86_64" ]]; then
  DONOR_MIHOMO=""
  if [[ -f "${HUB_ROOT}/vendor/mihomo" ]]; then
    DONOR_MIHOMO="${HUB_ROOT}/vendor/mihomo"
  elif command -v mihomo >/dev/null 2>&1; then
    DONOR_MIHOMO="$(command -v mihomo)"
  elif [[ -n "${HPCUSER_REAL_HOME:-}" ]] && [[ -r "${HPCUSER_REAL_HOME}/.local/bin/mihomo" ]]; then
    DONOR_MIHOMO="${HPCUSER_REAL_HOME}/.local/bin/mihomo"
  fi
  if [[ -n "${DONOR_MIHOMO}" ]] && [[ -r "${DONOR_MIHOMO}" ]]; then
    cp -f "${DONOR_MIHOMO}" "${AR_PERSONAL_BIN_DIR}/mihomo"
    chmod 700 "${AR_PERSONAL_BIN_DIR}/mihomo"
    echo "[ OK ] Staged private mihomo binary -> ${AR_PERSONAL_BIN_DIR}/mihomo"
  fi
fi

export PATH="${AR_PERSONAL_BIN_DIR}:${PATH}"
export TMPDIR="${AR_ISOLATED_TMP_DIR}"

# 3. Check isolated agy & codex availability
MISSING=0
if [[ ! -x "${AR_AGY_WRAPPER_BIN}" ]]; then
  echo "[WARN] Isolated Antigravity entry not found at: ${AR_AGY_WRAPPER_BIN}"
  MISSING=1
fi
if [[ -z "${AR_CODEX_BIN}" ]] || [[ ! -x "${AR_CODEX_BIN}" ]]; then
  echo "[WARN] Isolated Codex executable not found (checked ${AR_WORKSPACE_ROOT}/codex-npm and ${AR_PERSONAL_BIN_DIR})."
  MISSING=1
fi

# 4. Render machine-local paths into plugin templates & non-destructively merge plugins.json
PLUGIN_SRC="${HUB_ROOT}/plugins/auto-research"
HUB_ROOT="${HUB_ROOT}" PYTHON_BIN="${PYTHON_BIN}" PLUGIN_SRC="${PLUGIN_SRC}" \
  AGY_HOME="${AR_AGY_HOME}" WS_ROOT="${AR_WORKSPACE_ROOT}" "${PYTHON_BIN}" - <<'PY'
import json, os
from pathlib import Path

plugin_src = Path(os.environ["PLUGIN_SRC"])
hub_root = os.environ["HUB_ROOT"]
py_bin = os.environ["PYTHON_BIN"]
plugins_dir = str(Path(hub_root) / "plugins")

for stem in ("mcp_config", "hooks"):
    tpl = Path(hub_root) / "templates" / "plugin" / f"{stem}.template.json"
    dst = plugin_src / f"{stem}.json"
    dst.write_text(
        tpl.read_text(encoding="utf-8").replace("{{HUB_ROOT}}", hub_root).replace("{{PYTHON_BIN}}", py_bin),
        encoding="utf-8",
    )

def merge_plugins_manifest(manifest_path: Path) -> None:
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    data = {"entries": []}
    if manifest_path.is_file():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            pass
    entries = data.setdefault("entries", [])
    if not any(isinstance(e, dict) and e.get("path") == plugins_dir for e in entries):
        entries.append({"path": plugins_dir})
    manifest_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

merge_plugins_manifest(Path(os.environ["AGY_HOME"]) / ".agents" / "plugins.json")
merge_plugins_manifest(Path(os.environ["AGY_HOME"]) / ".gemini" / "config" / "plugins.json")
merge_plugins_manifest(Path(os.environ["WS_ROOT"]) / ".agents" / "plugins.json")
PY

# 5. Install & enable Antigravity plugin inside isolated HOME + run full self-check
if [[ -x "${AR_AGY_WRAPPER_BIN}" ]]; then
  AR_DEFER_SYNC=1 "${HUB_ROOT}/scripts/sync_plugin.sh"
fi

if [[ "${MISSING}" -eq 0 ]]; then
  AUTO_RESEARCH_HOME="${HUB_ROOT}" "${PYTHON_BIN}" "${HUB_ROOT}/scripts/self_check.py"
  if [[ -x "$HUB_ROOT/.git/hpc-sync/sync" ]]; then
    "$HUB_ROOT/.git/hpc-sync/sync" publish
  fi
fi

echo ""
echo "=== Auto Research Hub Ready ==="
echo "  Launcher (isolated tmux '${AR_TMUX_SOCKET_NAME}'): ${AR_PERSONAL_BIN_DIR}/agy-research -t ar_demo"
echo "  Quick status / doctor : ${AR_PERSONAL_BIN_DIR}/agy-research --doctor"
echo "  24/7 Local Mihomo     : python3 ${HUB_ROOT}/proxy/setup_local_mihomo.py setup --prompt-url"
