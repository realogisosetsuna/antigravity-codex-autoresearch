#!/usr/bin/env bash
set -euo pipefail

SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
HUB_ROOT="$(cd -- "$(dirname -- "${SCRIPT_PATH}")/.." && pwd)"
PLUGIN_SRC="${HUB_ROOT}/plugins/auto-research"
PYTHON_BIN="${PYTHON_BIN:-$(command -v /usr/bin/python3 || command -v python3)}"

eval "$(AUTO_RESEARCH_HOME="${HUB_ROOT}" "${PYTHON_BIN}" "${HUB_ROOT}/scripts/ar_config.py" --print-shell-env)"
AGY_EXEC="${AGY_BIN:-${AR_AGY_WRAPPER_BIN}}"

# Render machine-local absolute paths into plugin mcp_config.json & hooks.json from templates
HUB_ROOT="${HUB_ROOT}" PYTHON_BIN="${PYTHON_BIN}" PLUGIN_SRC="${PLUGIN_SRC}" "${PYTHON_BIN}" - <<'PY'
import os
from pathlib import Path

plugin_src = Path(os.environ["PLUGIN_SRC"])
hub_root = os.environ["HUB_ROOT"]
py_bin = os.environ["PYTHON_BIN"]

for stem in ("mcp_config", "hooks"):
    tpl = Path(hub_root) / "templates" / "plugin" / f"{stem}.template.json"
    dst = plugin_src / f"{stem}.json"
    text = tpl.read_text(encoding="utf-8")
    text = text.replace("{{HUB_ROOT}}", hub_root).replace("{{PYTHON_BIN}}", py_bin)
    dst.write_text(text, encoding="utf-8")
PY

# Always execute `agy plugin` through the isolated wrapper / HOME so nothing touches shared $HOME
export HOME="${AR_AGY_HOME}"
export XDG_CONFIG_HOME="${AR_AGY_HOME}/.config"
export XDG_CACHE_HOME="${AR_AGY_CACHE}"
export XDG_DATA_HOME="${AR_AGY_HOME}/.local/share"
export XDG_STATE_HOME="${AR_AGY_HOME}/.local/state"
export TMPDIR="${AR_ISOLATED_TMP_DIR}"

"${AGY_EXEC}" plugin validate "${PLUGIN_SRC}"
"${AGY_EXEC}" plugin install "${PLUGIN_SRC}"
"${AGY_EXEC}" plugin enable auto-research
"${AGY_EXEC}" plugin list

# Optional, machine-local Git integration, installed only in the isolated maintainer checkout.
if [[ "${AR_DEFER_SYNC:-0}" != 1 && -x "$HUB_ROOT/.git/hpc-sync/sync" ]]; then
  "$HUB_ROOT/.git/hpc-sync/sync" publish
fi
