#!/usr/bin/env python3
"""Shared path, isolation profile, and cluster configuration loader for Auto Research Hub.

Supports two operating topologies seamlessly:
1. Shared-Account Isolated HPC Mode (auto-detected when hosted inside an isolated user workspace
   such as `/DEMOFS/.../hpcuser/antigravity-codex-autoresearch` containing `.isolated-agy` / `bin/hpcuser-agy`,
   or explicitly configured via `isolation.enabled` in `config/cluster.local.json`):
   - Pins all personal configs, plugin manifests, caches, logs, launchers, and Mihomo state strictly
     inside `WORKSPACE_ROOT` (never touching shared `$HOME` `/HOME/<shared_acct>`).
   - Routes Codex SQLite WAL/SHM and staged binaries to node-local ext4 (`/var/tmp/<owner>-ar-<uid>-<ns>`)
     to eliminate Lustre `SIGBUS` crashes and 200+ MB SQLite snapshot stalls while keeping `auth.json`
     coherent with interactive `hpcuser-codex`.
   - Uses an isolated `tmux -L <socket_name>` server and user-space `setsid`+`flock` Mihomo supervisor.
2. Standalone Single-User Node / Multi-Node SSH Mode:
   - Preserves standard `$HOME` paths and single-node/multi-node auto-discovery out of the box.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import socket
import stat
from pathlib import Path
from typing import Any

HUB_ROOT = Path(os.environ.get("AUTO_RESEARCH_HOME") or Path(__file__).resolve().parents[1]).resolve()


def _detect_default_isolated_root() -> Path | None:
    """Detect whether HUB_ROOT sits inside an isolated shared-account workspace (e.g. `.../hpcuser`)."""
    env_root = os.environ.get("AUTO_RESEARCH_ISOLATED_ROOT", "").strip()
    if env_root:
        p = Path(env_root).expanduser().resolve()
        if p.is_dir():
            return p

    parent = HUB_ROOT.parent
    markers = (
        parent / ".isolated-agy",
        parent / ".isolated-codex",
        parent / "bin" / "hpcuser-agy",
        parent / "bin" / "hpcuser-codex",
    )
    if any(m.exists() for m in markers):
        return parent
    return None


def _read_json_if_exists(path: Path | None) -> dict[str, Any] | None:
    if path and path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return None


def load_cluster_config() -> tuple[dict[str, Any], bool]:
    """Return `(config_dict, is_custom_local)`."""
    detected_iso_root = _detect_default_isolated_root()
    raw_home = Path.home().resolve()
    cfg_home_base = (
        (detected_iso_root / ".isolated-agy" / "home")
        if (detected_iso_root and (detected_iso_root / ".isolated-agy" / "home").is_dir())
        else (detected_iso_root or raw_home)
    )

    candidates = [
        Path(os.environ["AUTO_RESEARCH_CLUSTER_CONFIG"]) if os.environ.get("AUTO_RESEARCH_CLUSTER_CONFIG") else None,
        HUB_ROOT / "config" / "cluster.local.json",
        cfg_home_base / ".config" / "auto-research" / "cluster.json",
    ]
    for c in candidates:
        loaded = _read_json_if_exists(c)
        if loaded is not None:
            return loaded, True

    example = HUB_ROOT / "config" / "cluster.example.json"
    base = _read_json_if_exists(example) or {}

    host = socket.gethostname().split(".")[0].strip() or "local"
    eff_home = detected_iso_root or raw_home
    owner_user = os.environ.get("USER") or eff_home.name
    default_disks = (
        [str(eff_home), "/var/tmp", "/dev/shm"]
        if detected_iso_root
        else ["/mnt/data", "/mnt/data1", "/mnt/data2", "/mnt/data3", "/mnt/data4", "/mnt/nas2", str(eff_home)]
    )
    base["nodes"] = {
        host: {
            "ip": "127.0.0.1",
            "user": owner_user,
            "home": str(eff_home),
            "disks": default_disks,
        }
    }
    return base, False


# This branch is a single-user deployment backup. Other installations can opt out locally.
DEFAULT_FULL_ACCESS = True


def autonomous_tools() -> bool:
    """Read the installation policy. Never accept a project-supplied override."""
    try:
        file = HUB_ROOT / "config/autonomy.local.json"
        if HUB_ROOT != Path(__file__).resolve().parents[1] or file.parent.resolve() != file.parent:
            return False
        try:
            mode = file.lstat().st_mode
        except FileNotFoundError:
            return DEFAULT_FULL_ACCESS
        if not stat.S_ISREG(mode):
            return False
        with os.fdopen(os.open(file, os.O_RDONLY | os.O_NOFOLLOW), encoding="utf-8") as handle:
            consent = json.load(handle)
        return isinstance(consent, dict) and consent.get("full_access") is True
    except (OSError, ValueError, RuntimeError):
        return False


class RuntimeProfile:
    """Resolved isolation & runtime directory layout."""

    def __init__(self, cfg: dict[str, Any] | None = None) -> None:
        if cfg is None:
            cfg, _ = load_cluster_config()
        self.cfg = cfg
        iso_cfg = cfg.get("isolation") or {}
        detected_root = _detect_default_isolated_root()

        if "enabled" in iso_cfg:
            self.isolated_mode = bool(iso_cfg.get("enabled"))
        else:
            self.isolated_mode = detected_root is not None

        if self.isolated_mode:
            ws_str = str(iso_cfg.get("workspace_root") or (detected_root or HUB_ROOT.parent)).strip()
            self.workspace_root = Path(ws_str).expanduser().resolve()
            self.owner_tag = str(iso_cfg.get("owner_tag") or self.workspace_root.name).strip() or "isolated"
        else:
            self.workspace_root = Path.home().resolve()
            self.owner_tag = str(iso_cfg.get("owner_tag") or os.environ.get("USER") or self.workspace_root.name).strip()

        canon_seed = f"{self.workspace_root}:{HUB_ROOT}"
        self.namespace = hashlib.sha256(canon_seed.encode("utf-8")).hexdigest()[:12]

        if self.isolated_mode:
            self.agy_root = Path(str(iso_cfg.get("agy_root") or (self.workspace_root / ".isolated-agy"))).resolve()
            self.agy_home = self.agy_root / "home"
            self.agy_cache = self.agy_root / "cache"
            self.personal_bin_dir = Path(str(iso_cfg.get("bin_dir") or (self.workspace_root / "bin"))).resolve()
            self.codex_home = Path(str(iso_cfg.get("codex_home") or (self.workspace_root / ".codex"))).resolve()
            self.hf_home = Path(str(iso_cfg.get("hf_home") or (self.workspace_root / ".cache" / "huggingface"))).resolve()
            self.mihomo_dir = Path(
                str((cfg.get("local_mihomo") or {}).get("conf_dir") or (self.agy_root / "mihomo"))
            ).resolve()
            self.enforce_write_boundary = bool(iso_cfg.get("enforce_write_boundary", True))
            raw_allowed = iso_cfg.get("allowed_write_roots") or [str(self.workspace_root)]
            self.allowed_write_roots = tuple(str(Path(p).expanduser().resolve(strict=False)) for p in raw_allowed if p)
            self.tmux_socket_name = str(iso_cfg.get("tmux_socket_name") or f"{self.owner_tag}_ar").strip()
            self.use_node_local_sqlite = bool(iso_cfg.get("use_node_local_sqlite", True))
            self.stage_codex_binary = bool(iso_cfg.get("stage_codex_binary_to_local_disk", True))
        else:
            self.agy_root = self.workspace_root
            self.agy_home = self.workspace_root
            self.agy_cache = self.workspace_root / ".cache"
            self.personal_bin_dir = self.workspace_root / ".local" / "bin"
            self.codex_home = self.workspace_root / ".codex"
            self.hf_home = self.agy_cache / "huggingface"
            self.mihomo_dir = self.workspace_root / ".config" / "mihomo" / "ai-research"
            self.enforce_write_boundary = bool(iso_cfg.get("enforce_write_boundary", False))
            raw_allowed = iso_cfg.get("allowed_write_roots") or []
            self.allowed_write_roots = tuple(str(Path(p).expanduser().resolve(strict=False)) for p in raw_allowed if p)
            self.tmux_socket_name = str(iso_cfg.get("tmux_socket_name") or "").strip()
            self.use_node_local_sqlite = bool(iso_cfg.get("use_node_local_sqlite", False))
            self.stage_codex_binary = bool(iso_cfg.get("stage_codex_binary_to_local_disk", False))

        self.runtime_dir = HUB_ROOT / ".runtime"
        self.isolated_tmp_dir = self.runtime_dir / "tmp"
        local_base = str(iso_cfg.get("node_local_base") or "/var/tmp").strip()
        self.node_local_dir = Path(local_base) / f"{self.owner_tag}-ar-{os.getuid()}-{self.namespace}"

        # Deterministic port defaults in isolated mode to prevent collisions on shared UIDs
        mihomo_cfg = cfg.get("local_mihomo") or {}
        if mihomo_cfg.get("proxy_port"):
            self.mihomo_proxy_port = int(mihomo_cfg["proxy_port"])
        elif self.isolated_mode:
            offset = (int(self.namespace[:4], 16) % 800) * 2
            self.mihomo_proxy_port = 28000 + offset
        else:
            self.mihomo_proxy_port = 27890

        if mihomo_cfg.get("ctrl_port"):
            self.mihomo_ctrl_port = int(mihomo_cfg["ctrl_port"])
        else:
            self.mihomo_ctrl_port = (self.mihomo_proxy_port + 1) if self.isolated_mode else 29090

        if mihomo_cfg.get("fallback_tunnel_port"):
            self.fallback_tunnel_port = int(mihomo_cfg["fallback_tunnel_port"])
        elif self.isolated_mode and self.owner_tag == "hpcuser":
            self.fallback_tunnel_port = 18432
        else:
            self.fallback_tunnel_port = 17899

        self.mihomo_daemon_mode = str(
            mihomo_cfg.get("daemon_mode") or ("supervisor" if self.isolated_mode else "systemd")
        ).strip()

    def ensure_isolated_tmp(self) -> Path:
        old_umask = os.umask(0o077)
        try:
            self.isolated_tmp_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(self.runtime_dir, 0o700)
            os.chmod(self.isolated_tmp_dir, 0o700)
        finally:
            os.umask(old_umask)
        return self.isolated_tmp_dir

    def ensure_node_local_dir(self) -> Path:
        """Create and validate a private 0700 directory on node-local disk (`/var/tmp`), falling back cleanly."""
        target = self.node_local_dir
        old_umask = os.umask(0o077)
        try:
            target.mkdir(mode=0o700, parents=True, exist_ok=True)
            if target.is_symlink() or target.stat().st_uid != os.getuid():
                raise RuntimeError(f"Unsafe ownership or symlink on {target}")
            os.chmod(target, 0o700)
            return target
        except Exception:
            fallback = self.runtime_dir / "local-fallback" / socket.gethostname().split(".")[0]
            fallback.mkdir(mode=0o700, parents=True, exist_ok=True)
            return fallback
        finally:
            os.umask(old_umask)

    def resolve_agy_wrapper(self) -> str:
        """Return wrapper (`hpcuser-agy`) when available in isolated mode, else raw `agy`."""
        candidates: list[str] = [os.environ.get("AGY_BIN", "")]
        if self.isolated_mode:
            candidates.extend(
                [
                    str(self.personal_bin_dir / f"{self.owner_tag}-agy"),
                    str(self.personal_bin_dir / "hpcuser-agy"),
                    str(self.personal_bin_dir / "agy"),
                ]
            )
        else:
            candidates.extend(
                [
                    shutil.which("agy") or "",
                    str(self.personal_bin_dir / "agy"),
                    str(self.workspace_root / "agy"),
                ]
            )
        for c in candidates:
            if c and os.path.isfile(c) and os.access(c, os.X_OK):
                return c
        return shutil.which("agy") or str(self.personal_bin_dir / "agy")

    def resolve_agy_raw_bin(self) -> str:
        candidates: list[str] = []
        if self.isolated_mode:
            candidates.append(str(self.personal_bin_dir / "agy"))
        candidates.extend(
            [
                os.environ.get("AGY_RAW_BIN", ""),
                shutil.which("agy") or "",
                str(self.personal_bin_dir / "agy"),
            ]
        )
        for c in candidates:
            if c and os.path.isfile(c) and os.access(c, os.X_OK):
                return c
        return str(self.personal_bin_dir / "agy")

    def resolve_codex_native_bin(self) -> str:
        """Locate isolated Codex CLI executable, preferring native static Rust binary over slow Lustre Node ESM."""
        explicit = os.environ.get("CODEX_BIN", "").strip()
        if explicit and os.path.isfile(explicit) and os.access(explicit, os.X_OK):
            return explicit

        ws = self.workspace_root
        native_candidates = [
            ws
            / "codex-npm"
            / "lib"
            / "node_modules"
            / "@openai"
            / "codex"
            / "node_modules"
            / "@openai"
            / "codex-linux-x64"
            / "vendor"
            / "x86_64-unknown-linux-musl"
            / "bin"
            / "codex",
            ws
            / "codex-npm"
            / "lib"
            / "node_modules"
            / "@openai"
            / "codex"
            / "node_modules"
            / "@openai"
            / "codex-linux-x64"
            / "vendor"
            / "x86_64-unknown-linux-musl"
            / "codex"
            / "codex",
            ws
            / "codex-npm"
            / "lib"
            / "node_modules"
            / "@openai"
            / "codex-linux-x64"
            / "vendor"
            / "x86_64-unknown-linux-musl"
            / "bin"
            / "codex",
            self.codex_home / "packages" / "standalone" / "current" / "bin" / "codex",
            ws / "codex-npm" / "bin" / "codex",
            self.personal_bin_dir / "codex",
        ]
        if not self.isolated_mode:
            which_c = shutil.which("codex")
            if which_c:
                native_candidates.append(Path(which_c))

        found_src: Path | None = None
        for cand in native_candidates:
            if cand.is_file() and os.access(cand, os.X_OK):
                found_src = cand
                break

        if found_src is None:
            # Last-resort fallback only if not isolated
            if self.isolated_mode:
                wrapper = self.personal_bin_dir / f"{self.owner_tag}-codex"
                if wrapper.is_file() and os.access(wrapper, os.X_OK):
                    return str(wrapper)
                raise FileNotFoundError(
                    f"Isolated Codex binary not found under `{ws}/codex-npm` or `{self.personal_bin_dir}` "
                    "(refusing to fall back to shared account PATH)."
                )
            w = shutil.which("codex")
            if w:
                return w
            raise FileNotFoundError("Cannot locate executable `codex` binary.")

        # Stage native ELF binary (and companion vendor helpers like `codex-code-mode-host`, `rg`, `bwrap`)
        # onto node-local ext4 to avoid Lustre OST read stalls without breaking relative helper lookup.
        if self.stage_codex_binary and found_src.name == "codex":
            try:
                with found_src.open("rb") as fh:
                    magic = fh.read(4)
                if magic == b"\x7fELF":
                    node_base = self.ensure_node_local_dir()
                    local_dir = node_base / "bin"
                    local_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

                    def _stage_exec(src_file: Path, dst_file: Path, meta_path: Path) -> None:
                        st_f = src_file.stat()
                        w_meta = {"src": str(src_file), "size": st_f.st_size, "mtime_ns": st_f.st_mtime_ns}
                        if not dst_file.is_file() or _read_json_if_exists(meta_path) != w_meta:
                            dst_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                            tmp_b = dst_file.parent / f".{dst_file.name}.tmp.{os.getpid()}"
                            shutil.copy2(src_file, tmp_b)
                            os.chmod(tmp_b, 0o700)
                            os.replace(tmp_b, dst_file)
                            meta_path.write_text(json.dumps(w_meta), encoding="utf-8")

                    staged = local_dir / "codex"
                    _stage_exec(found_src, staged, local_dir / "codex.meta.json")
                    for sib in found_src.parent.iterdir():
                        if sib.name != "codex" and sib.is_file() and os.access(sib, os.X_OK):
                            _stage_exec(sib, local_dir / sib.name, local_dir / f"{sib.name}.meta.json")
                    vendor_arch = found_src.parent.parent
                    for rel_sub in ("codex-path/rg", "codex-resources/bwrap"):
                        aux_src = vendor_arch / rel_sub
                        if aux_src.is_file() and os.access(aux_src, os.X_OK):
                            aux_dst = node_base / rel_sub
                            _stage_exec(aux_src, aux_dst, aux_dst.with_name(f"{aux_dst.name}.meta.json"))
                    return str(staged)
            except Exception:
                pass

        return str(found_src)

    def build_isolated_env(self, base_env: dict[str, str] | None = None) -> dict[str, str]:
        """Return an environment dictionary scrubbed of shared-account leaks and pinned to isolated dirs."""
        env = dict(base_env if base_env is not None else os.environ)
        env["AUTO_RESEARCH_HOME"] = str(HUB_ROOT)
        tmp_dir = self.ensure_isolated_tmp()
        env["TMPDIR"] = str(tmp_dir)

        if not self.isolated_mode:
            p_bin = str(self.personal_bin_dir)
            if p_bin not in env.get("PATH", "").split(":"):
                env["PATH"] = f"{p_bin}:{env.get('PATH', '')}"
            return env

        ws = str(self.workspace_root)
        # Scrub VSCode / shared-account hooks pointing outside `workspace_root`
        for var in (
            "PYTHONSTARTUP",
            "GIT_ASKPASS",
            "SSH_ASKPASS",
            "VSCODE_GIT_ASKPASS_NODE",
            "VSCODE_GIT_ASKPASS_MAIN",
            "VSCODE_GIT_ASKPASS_EXTRA_ARGS",
            "VSCODE_IPC_HOOK_CLI",
            "BUNDLED_DEBUGPY_PATH",
        ):
            val = env.get(var, "")
            if val and not val.startswith(ws + "/"):
                env.pop(var, None)

        real_home = env.get("HPCUSER_REAL_HOME") or env.get("HOME") or ""
        if real_home and real_home != str(self.agy_home):
            env["HPCUSER_REAL_HOME"] = real_home

        env["HOME"] = str(self.agy_home)
        env["XDG_CONFIG_HOME"] = str(self.agy_home / ".config")
        env["XDG_CACHE_HOME"] = str(self.agy_cache)
        env["XDG_DATA_HOME"] = str(self.agy_home / ".local" / "share")
        env["XDG_STATE_HOME"] = str(self.agy_home / ".local" / "state")
        env["PIP_CACHE_DIR"] = str(self.agy_cache / "pip")
        env["UV_CACHE_DIR"] = str(self.agy_cache / "uv")
        env["NPM_CONFIG_CACHE"] = str(self.agy_cache / "npm")
        env["CODEX_HOME"] = str(self.codex_home)
        env["HF_HOME"] = str(self.hf_home)

        pw_dir = self.workspace_root / ".tools" / "ms-playwright"
        if pw_dir.is_dir():
            env["PLAYWRIGHT_BROWSERS_PATH"] = str(pw_dir)

        # Build isolated-first PATH (excluding shared `/HOME/.../.local/bin` or `~/.nvm` shadowing)
        prepend_dirs = [
            str(self.personal_bin_dir),
            str(self.workspace_root / "codex-npm" / "bin"),
        ]
        if self.stage_codex_binary:
            staged_bin = self.node_local_dir / "bin"
            if staged_bin.is_dir():
                prepend_dirs.insert(0, str(staged_bin))
            staged_rg = self.node_local_dir / "codex-path"
            if staged_rg.is_dir():
                prepend_dirs.append(str(staged_rg))
        aris_bin = self.workspace_root / ".isolated-codex" / "home" / "envs" / "aris-toolchain" / "bin"
        if aris_bin.is_dir():
            prepend_dirs.append(str(aris_bin))
        ffmpeg_dir = self.workspace_root / ".tools" / "ffmpeg" / "ffmpeg-7.0.2-amd64-static"
        if ffmpeg_dir.is_dir():
            prepend_dirs.append(str(ffmpeg_dir))

        existing_parts = [p for p in env.get("PATH", "").split(":") if p]
        merged: list[str] = []
        for p in prepend_dirs + existing_parts:
            if p not in merged:
                merged.append(p)
        env["PATH"] = ":".join(merged)
        return env


def get_runtime_profile() -> RuntimeProfile:
    cfg, _ = load_cluster_config()
    return RuntimeProfile(cfg)


def project_path(path: Path | str, *, write: bool = False) -> Path:
    """Resolve project inputs and outputs, including symlinks, under the local isolation policy."""
    profile = get_runtime_profile()
    target = Path(path).expanduser().resolve()
    if profile.enforce_write_boundary:
        roots = profile.allowed_write_roots or (str(profile.workspace_root),)
        if not any(target.is_relative_to(root) for root in roots):
            raise ValueError(f"Path outside isolated workspace: {target}")
        private = [profile.codex_home, profile.agy_root, profile.mihomo_dir,
                   profile.workspace_root / ".isolated-codex", profile.workspace_root / ".gemini",
                   profile.workspace_root / ".ssh"]
        if any(target.is_relative_to(base) for base in private):
            raise ValueError(f"Private runtime path is not a project path: {target}")
    if write:
        for key in ("frozen_readonly_paths", "production_protected_paths"):
            if any(target.is_relative_to(Path(base).expanduser().resolve()) for base in profile.cfg.get(key) or () if base):
                raise ValueError(f"Refusing to change protected path: {target}")
    return target


# Backward-compatible module-level constant pointing to the effective isolated workspace root (never shared $HOME)
_BOOTSTRAP_PROFILE = RuntimeProfile(_read_json_if_exists(HUB_ROOT / "config" / "cluster.local.json") or {})
USER_HOME: Path = _BOOTSTRAP_PROFILE.workspace_root


def control_path(project: Path, name: str, *, write: bool = False) -> Path:
    """Keep the ledger in place when a project uses a dedicated state directory."""
    root = project_path(project, write=write)
    target = root / name
    if name in ("RESEARCH_GOAL.json", "HYPOTHESIS_TREE.json"):
        state = root / "state"
        control = state / "auto-research"
        if not state.is_symlink() and (control.is_dir() or control.is_symlink()):
            if control.is_symlink() or target.exists() or target.is_symlink():
                raise ValueError("Conflicting or linked research control files")
            target = control / name
    result = project_path(target, write=write)
    if target.is_symlink() or not result.is_relative_to(root):
        raise ValueError("Expected an in-project regular control file")
    return result


def _print_shell_env() -> int:
    prof = get_runtime_profile()
    pairs = {
        "AR_ISOLATED_MODE": "1" if prof.isolated_mode else "0",
        "AR_OWNER_TAG": prof.owner_tag,
        "AR_NAMESPACE": prof.namespace,
        "AR_WORKSPACE_ROOT": str(prof.workspace_root),
        "AR_AGY_HOME": str(prof.agy_home),
        "AR_AGY_CACHE": str(prof.agy_cache),
        "AR_PERSONAL_BIN_DIR": str(prof.personal_bin_dir),
        "AR_AGY_WRAPPER_BIN": prof.resolve_agy_wrapper(),
        "AR_AGY_RAW_BIN": prof.resolve_agy_raw_bin(),
        "AR_CODEX_HOME": str(prof.codex_home),
        "AR_HF_HOME": str(prof.hf_home),
        "AR_MIHOMO_DIR": str(prof.mihomo_dir),
        "AR_MIHOMO_PROXY_PORT": str(prof.mihomo_proxy_port),
        "AR_MIHOMO_CTRL_PORT": str(prof.mihomo_ctrl_port),
        "AR_FALLBACK_TUNNEL_PORT": str(prof.fallback_tunnel_port),
        "AR_MIHOMO_DAEMON_MODE": prof.mihomo_daemon_mode,
        "AR_TMUX_SOCKET_NAME": prof.tmux_socket_name,
        "AR_ISOLATED_TMP_DIR": str(prof.ensure_isolated_tmp()),
    }
    try:
        pairs["AR_CODEX_BIN"] = prof.resolve_codex_native_bin()
    except FileNotFoundError:
        pairs["AR_CODEX_BIN"] = ""

    for k, v in pairs.items():
        print(f"{k}={shlex.quote(v)}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Inspect Auto Research runtime & isolation configuration")
    ap.add_argument("--print-shell-env", action="store_true", help="Emit shell variable assignments")
    ap.add_argument("--json", action="store_true", help="Emit resolved runtime profile as JSON")
    args = ap.parse_args()
    if args.print_shell_env:
        return _print_shell_env()
    prof = get_runtime_profile()
    payload = {
        "hub_root": str(HUB_ROOT),
        "isolated_mode": prof.isolated_mode,
        "owner_tag": prof.owner_tag,
        "namespace": prof.namespace,
        "workspace_root": str(prof.workspace_root),
        "agy_home": str(prof.agy_home),
        "personal_bin_dir": str(prof.personal_bin_dir),
        "codex_home": str(prof.codex_home),
        "mihomo_dir": str(prof.mihomo_dir),
        "mihomo_proxy_port": prof.mihomo_proxy_port,
        "mihomo_ctrl_port": prof.mihomo_ctrl_port,
        "fallback_tunnel_port": prof.fallback_tunnel_port,
        "mihomo_daemon_mode": prof.mihomo_daemon_mode,
        "tmux_socket_name": prof.tmux_socket_name,
        "enforce_write_boundary": prof.enforce_write_boundary,
        "allowed_write_roots": list(prof.allowed_write_roots),
        "use_node_local_sqlite": prof.use_node_local_sqlite,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
