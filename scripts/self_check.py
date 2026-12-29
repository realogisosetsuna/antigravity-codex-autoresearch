#!/usr/bin/env python3
"""End-to-end verification suite for Auto Research Hub (Standalone & Shared-Account Isolated HPC)."""

from __future__ import annotations

import ast
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

HUB = Path(os.environ.get("AUTO_RESEARCH_HOME") or Path(__file__).resolve().parents[1]).resolve()
sys.path.insert(0, str(HUB / "scripts"))
from research_state import VERSION
from ar_config import RuntimeProfile, autonomous_tools, get_runtime_profile  # noqa: E402

LIVE_PROFILE = get_runtime_profile()
TMP_BASE = LIVE_PROFILE.ensure_isolated_tmp()
PLUGIN_DIR = HUB / "plugins" / "auto-research"
MCP_SCRIPT = HUB / "mcp" / "codex_astra_mcp.py"
PRE_HOOK = HUB / "hooks" / "pre_tool_guard.py"
STOP_HOOK = HUB / "hooks" / "stop_goal_gate.py"
INIT_SH = HUB / "scripts" / "init_experiment.sh"
LOG_PY = HUB / "scripts" / "log_experiment.py"
CLUSTER_CTL = HUB / "scripts" / "cluster_ctl.py"
MIHOMO_SETUP = HUB / "proxy" / "setup_local_mihomo.py"
LAUNCHER = HUB / "bin" / "agy-research"
HANDOFF_PY = HUB / "scripts" / "session_handoff.py"
PYTHON_BIN = sys.executable

PASS_COUNT = 0


def check(cond: bool, label: str, detail: str = "") -> None:
    global PASS_COUNT
    if not cond:
        print(f"[FAIL] {label}" + (f": {detail}" if detail else ""))
        raise AssertionError(label)
    PASS_COUNT += 1
    print(f"[ OK ] {label}" + (f" ({detail})" if detail else ""))


def ensure_plugin_rendered() -> None:
    for stem in ("mcp_config", "hooks"):
        tpl = HUB / "templates" / "plugin" / f"{stem}.template.json"
        dst = PLUGIN_DIR / f"{stem}.json"
        if tpl.is_file():
            dst.write_text(
                tpl.read_text(encoding="utf-8")
                .replace("{{HUB_ROOT}}", str(HUB))
                .replace("{{PYTHON_BIN}}", PYTHON_BIN),
                encoding="utf-8",
            )


def run_json_hook(script: Path, payload: dict, extra_env: dict[str, str] | None = None) -> dict:
    env = LIVE_PROFILE.build_isolated_env()
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [PYTHON_BIN, str(script)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    check(proc.returncode == 0, f"{script.name} exit 0", proc.stderr.strip())
    return json.loads(proc.stdout.strip() or "{}")


def test_isolation_and_binaries() -> None:
    ensure_plugin_rendered()
    agy = LIVE_PROFILE.resolve_agy_wrapper()
    codex = LIVE_PROFILE.resolve_codex_native_bin()
    check(os.path.isfile(agy) and os.access(agy, os.X_OK), "isolated agy launcher executable", agy)
    check(os.path.isfile(codex) and os.access(codex, os.X_OK), "isolated codex binary executable", codex)

    if LIVE_PROFILE.isolated_mode:
        ws_str = str(LIVE_PROFILE.workspace_root)
        check(
            agy.startswith(ws_str + "/"),
            "agy resolves inside isolated workspace (never shared $HOME)",
            agy,
        )
        check(
            not codex.startswith("/HOME/"),
            "codex avoids shared account ~/.nvm binary",
            codex,
        )
        t0 = time.monotonic()
        ver_res = subprocess.run([codex, "--version"], capture_output=True, text=True, timeout=10)
        dt_ms = round((time.monotonic() - t0) * 1000.0, 1)
        check(
            ver_res.returncode == 0 and dt_ms < 1500.0,
            "native/staged Rust codex fast startup (<1.5s, bypassing Lustre Node ESM)",
            f"{ver_res.stdout.strip()} in {dt_ms}ms",
        )
        check(
            bool(LIVE_PROFILE.tmux_socket_name),
            "isolated tmux server socket configured",
            LIVE_PROFILE.tmux_socket_name,
        )

    launcher_txt = LAUNCHER.read_text(encoding="utf-8")
    check(
        "SANDBOXED=0" in launcher_txt and '"enableTerminalSandbox":false' in launcher_txt and "AR_TMUX_SOCKET_NAME" in launcher_txt,
        "agy-research configures isolated tmux + unsandboxed GPU/Slurm/network",
    )
    check("--handoff" in launcher_txt and "session_handoff.py" in launcher_txt, "agy-research supports --handoff generation rotation")
    res_ho = subprocess.run(
        [PYTHON_BIN, str(HANDOFF_PY), "--help"],
        capture_output=True,
        text=True,
        env=LIVE_PROFILE.build_isolated_env(),
        timeout=10,
    )
    check(res_ho.returncode == 0 and "auto-relay" in res_ho.stdout and "search-history" in res_ho.stdout, "session_handoff.py CLI ready")

    env = LIVE_PROFILE.build_isolated_env()
    res = subprocess.run(
        [agy, "plugin", "validate", str(PLUGIN_DIR)],
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
    )
    check(
        res.returncode == 0,
        "agy plugin validate (isolated HOME)",
        (res.stdout + " " + res.stderr).strip(),
    )
    mcp_cfg = json.loads((PLUGIN_DIR / "mcp_config.json").read_text(encoding="utf-8"))
    srv_cfg = mcp_cfg["mcpServers"]["astra"]
    check(srv_cfg["env"]["AUTO_RESEARCH_HOME"] == str(HUB) and str(MCP_SCRIPT) in srv_cfg["args"],
          "astra MCP uses the isolated hub")
    check(
        int(srv_cfg.get("timeoutSeconds") or 0) >= 1800,
        "mcp_config.json declares timeoutSeconds >= 1800 (prevents 3m0s client cutoff)",
        f"timeoutSeconds={srv_cfg.get('timeoutSeconds')}",
    )


def test_mcp_protocol_and_isolation(mock_cfg_env: dict[str, str], mock_raw_dir: str, outside_dir: str) -> None:
    sys.path.insert(0, str(HUB / "mcp"))
    # Exercise the shipped defaults even when the caller has personal overrides.
    with patch.dict(os.environ, mock_cfg_env):
        for key in ("ASTRA_MODEL", "ASTRA_REASONING_EFFORT", "ASTRA_ALLOW_SHORT_TIMEOUT"):
            os.environ.pop(key, None)
        import codex_astra_mcp as mcp_mod

        check(mcp_mod.clamp_timeout(120, "high") >= 1800, "Legacy efforts inherit the ultra timeout floor")
        check(mcp_mod.run_settings({}) == ("gpt-6.3-astra", "ultra", 2400, 2400), "MCP Astra defaults")
        check(mcp_mod.clamp_timeout(120, "ultra") >= 1800, "Ultra timeout floor")
        check(mcp_mod.clamp_wait_sec(7200, 0) < 3600, "MCP wait fits the transport timeout")
        check(mcp_mod.clamp_timeout(900, "persistent") == 900, "Persistent respects a shorter budget")
        check(mcp_mod.clamp_timeout(9000, "persistent") == 7200, "Persistent budget is bounded")
        for profile in ("astra-ro", "astra-code"):
            cfg = (HUB / "codex_profiles" / f"{profile}.toml").read_text()
            check(f'model = "{mcp_mod.DEFAULT_MODEL}"' in cfg and
                  f'model_reasoning_effort = "{mcp_mod.DEFAULT_EFFORT}"' in cfg, f"{profile} matches MCP")

        check(mcp_mod.handle_astra_wait({"job_id": "../other"})[1],
              "Astra recovery accepts job IDs only, never arbitrary paths")
        _, error = mcp_mod.resolve_cwd(outside_dir, get_runtime_profile())
        check(bool(error), "Read-only Astra tasks also reject directories outside the isolated workspace")

        # Inspect actual CLI arguments without starting Codex or consuming quota.
        with tempfile.TemporaryDirectory(dir=Path(mock_raw_dir).parent) as tmp, \
                patch.object(mcp_mod, "check_git_state", return_value=(True, True)), \
                patch.object(mcp_mod, "start_codex_job") as launch, \
                patch.object(mcp_mod, "await_job_with_progress", return_value=("pending", False)) as wait, \
                patch.object(tempfile, "mkdtemp", return_value=tmp):
            for name, extra in (
                ("astra_consult", {}), ("astra_code", {}), ("astra_resume", {"thread_id": "test"}),
                ("astra_review", {}), ("astra_review", {"focus_prompt": "leakage"}),
            ):
                for override in ({}, {"reasoning_effort": "persistent"}):
                    args = {"cwd": tmp, "prompt": "test", **extra, **override}
                    mcp_mod.TOOL_HANDLERS[name](args)
                    call = launch.call_args.kwargs
                    cmd = call["cmd"]
                    effort = override.get("reasoning_effort", "ultra")
                    check(
                        "--no-daemon" in cmd and any(arg.startswith("sqlite_home=") for arg in cmd)
                        and cmd[cmd.index("-m") + 1] == "gpt-6.3-astra"
                        and f'model_reasoning_effort="{effort}"' in cmd
                        and call["timeout_sec"] == (7200 if override else 2400)
                        and wait.call_args.args[1] == (0 if override else 2400)
                        and call["sandbox_label"] == (("danger-full-access"+("+worktree" if name=="astra_code" else "")) if mcp_mod.autonomous_tools() else ("workspace-write+worktree" if name=="astra_code" else "read-only"))
                        and ('approval_policy="never"' in cmd)
                        and (not mcp_mod.autonomous_tools() or 'sandbox_mode="danger-full-access"' in cmd),
                        f"{name} via {call['tool_name']} uses 6.3 {effort} with correct wait and sandbox",
                    )

    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "self-check", "version": VERSION},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "astra_code",
                "arguments": {"prompt": "test", "cwd": mock_raw_dir},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "astra_code",
                "arguments": {"prompt": "test", "cwd": outside_dir},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "astra_wait",
                "arguments": {"job_id": "19700101_000000_astra_consult_0000000000000000", "wait_sec": 0},
            },
        },
    ]
    stdin_data = "\n".join(json.dumps(r) for r in requests) + "\n"
    env = LIVE_PROFILE.build_isolated_env()
    env.update(mock_cfg_env)
    env.pop("ASTRA_MODEL", None)
    env.pop("ASTRA_REASONING_EFFORT", None)
    proc = subprocess.run(
        [PYTHON_BIN, "-u", str(MCP_SCRIPT)],
        input=stdin_data,
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    check(proc.returncode == 0, "MCP stdio process clean exit", proc.stderr.strip())
    lines = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
    by_id = {m["id"]: m for m in lines if "id" in m}
    check(set(by_id.keys()) == {1, 2, 3, 4, 5}, "MCP multi-threaded responses match all request IDs", f"ids={sorted(by_id.keys())}")
    tools = by_id[2]["result"]["tools"]
    tool_names = [t["name"] for t in tools]
    check(
        tool_names == ["astra_consult", "astra_code", "astra_resume", "astra_review", "astra_wait", "astra_cycle"],
        "MCP tools/list exposes all 6 Astra tools (including astra_wait)",
        ",".join(tool_names),
    )
    for t in tools:
        props = t["inputSchema"]["properties"]
        if t["name"] == "astra_review":
            check({"review_id", "changes"} <= set(props) and props["purpose"]["default"] == "launch"
                  and set(props["purpose"]["enum"]) == {"launch", "alignment"}, "Experiment preflight schema")
        if t["name"] == "astra_cycle":
            check(set(props) == {"ack", "reason", "job_id", "submit", "implement", "token", "cwd"}, "Astra cycle decision schema")
        elif t["name"] == "astra_wait":
            check({"job_id", "wait_sec", "cwd"} <= set(props), "astra_wait schema exposes job_id, wait_sec & cwd")
        else:
            check(set(props["context_profile"]["enum"]) == {"auto", "inherit", "standard", "extended"}
                  and "context_budget" in props, f"{t['name']} exposes optional window settings")
            effort = props["reasoning_effort"]
            check(effort["default"] == "ultra" and {"ultra", "persistent"} == set(effort["enum"])
                  and "background" in props and "gpt-6.3-astra" in t["description"],
                  f"{t['name']} advertises 6.3 Ultra + Persistent and background mode")
    check(by_id[3]["result"]["isError"] is True, "MCP blocks writes to configured frozen_readonly_paths")
    check(
        by_id[4]["result"]["isError"] is True and "outside isolated workspace" in by_id[4]["result"]["content"][0]["text"],
        "MCP blocks writes outside allowed_write_roots",
    )
    check(
        by_id[5]["result"]["isError"] is True and "No matching job in this project." in by_id[5]["result"]["content"][0]["text"],
        "astra_wait cleanly reports unknown job_id",
    )


def test_cluster_slurm_and_proxy_clis(mock_cfg_env: dict[str, str], mock_raw_dir: str, mock_ws_dir: Path) -> None:
    res_help = subprocess.run(
        [PYTHON_BIN, str(CLUSTER_CTL), "--help"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    check(
        res_help.returncode == 0 and "slurm-submit" in res_help.stdout and "slurm-cancel" in res_help.stdout,
        "cluster_ctl.py exposes Slurm & SSH subcommands",
    )

    env = LIVE_PROFILE.build_isolated_env()
    env.update(mock_cfg_env)
    res_forbid = subprocess.run(
        [
            PYTHON_BIN,
            str(CLUSTER_CTL),
            "sync",
            "--src",
            str(mock_ws_dir),
            "--dst",
            f"{mock_raw_dir}/sub",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    check(res_forbid.returncode != 0, "cluster_ctl.py blocks sync into frozen_readonly_paths")

    exp_wdir = mock_ws_dir / "slurm_dry_exp"
    exp_wdir.mkdir(parents=True, exist_ok=True)
    res_dry = subprocess.run(
        [
            PYTHON_BIN,
            str(CLUSTER_CTL),
            "slurm-submit",
            "--name",
            "unit_smoke",
            "--workdir",
            str(exp_wdir),
            "--partition",
            "temp",
            "--gpus",
            "0,1",
            "--cmd",
            "python3 -c 'print(1)'",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    check(res_dry.returncode == 0, "cluster_ctl.py slurm-submit --dry-run (temp/gpu08) succeeds")
    dry_meta = json.loads(res_dry.stdout)
    sbatch_txt = Path(dry_meta["sbatch_script"]).read_text(encoding="utf-8")
    check(
        "hpcuser" not in dry_meta["job_name"].lower()
        and "HF_HUB_OFFLINE=1" in sbatch_txt
        and "/dev/shm/hpcuser_" in sbatch_txt
        and "trap cleanup_ar_scratch EXIT" in sbatch_txt,
        "Generated temp/gpu08 sbatch strips owner tag from job_name, sets HF_HUB_OFFLINE=1 & /dev/shm scratch cleanup",
        dry_meta["job_name"],
    )

    res_dry_ai = subprocess.run(
        [
            PYTHON_BIN,
            str(CLUSTER_CTL),
            "slurm-submit",
            "--name",
            "unit_smoke",
            "--workdir",
            str(exp_wdir),
            "--partition",
            "ai",
            "--cmd",
            "python3 -c 'print(1)'",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    check(
        res_dry_ai.returncode == 0 and json.loads(res_dry_ai.stdout)["job_name"].startswith("hpcuser_ar_"),
        "Generated non-gpu08 sbatch preserves owner prefix hpcuser_ar_",
        json.loads(res_dry_ai.stdout)["job_name"] if res_dry_ai.returncode == 0 else res_dry_ai.stderr,
    )

    # The negative ownership test must never reach either live scheduler.
    fake_bin = mock_ws_dir / "slurm_mocks"
    fake_bin.mkdir()
    for name, body in (("scontrol", "echo JobName=other WorkDir=/other"), ("scancel", "exit 0")):
        stub = fake_bin / name
        stub.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        stub.chmod(0o700)
    res_cancel_unowned = subprocess.run(
        [PYTHON_BIN, str(CLUSTER_CTL), "slurm-cancel", "--job-id", "999999999"],
        capture_output=True,
        text=True,
        env={**env, "PATH": str(fake_bin)},
        timeout=10,
    )
    check(res_cancel_unowned.returncode != 0 and "REFUSING" in res_cancel_unowned.stdout + res_cancel_unowned.stderr, "cluster_ctl.py slurm-cancel refuses unverified/unowned job IDs")

    res_mihomo = subprocess.run(
        [PYTHON_BIN, str(MIHOMO_SETUP), "setup", "--help"],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    check(res_mihomo.returncode == 0 and "--prompt-url" in res_mihomo.stdout, "setup_local_mihomo.py CLI ready")

    res_mihomo_sync = subprocess.run(
        [PYTHON_BIN, str(MIHOMO_SETUP), "sync-dns", "--help"],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    check(res_mihomo_sync.returncode == 0, "setup_local_mihomo.py sync-dns subcommand ready")

    sys.path.insert(0, str(HUB / "proxy"))
    import setup_local_mihomo as mihomo_mod  # noqa: E402

    fake_prov = mock_ws_dir / "fake_sub.yaml"
    fake_prov.write_text(
        "dns:\n  enable: true\n  nameserver-policy:\n    +.provider.invalid: tcp://sample-dns.resolver.invalid:8080\nproxies: []\n",
        encoding="utf-8",
    )
    dns_blk = mihomo_mod.extract_provider_dns_block(fake_prov, gw=("192.0.2.80", 3128))
    check(
        "tcp://sample-dns.resolver.invalid:8080#HPC-GATEWAY" in dns_blk and "+.provider.invalid" in dns_blk,
        "setup_local_mihomo.py inherits private nameserver-policy and chains via #HPC-GATEWAY",
    )

    res_mihomo_st = subprocess.run(
        [PYTHON_BIN, str(MIHOMO_SETUP), "status", "--no-probe"],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    check(res_mihomo_st.returncode == 0 and "isolated-supervisor" in res_mihomo_st.stdout, "setup_local_mihomo.py uses isolated user-space supervisor")


def test_hooks_and_project_lifecycle(
    mock_cfg_env: dict[str, str],
    mock_slurm_allow_env: dict[str, str],
    mock_raw_dir: str,
    mock_ws_dir: Path,
    outside_dir: str,
) -> None:
    cwd_str = str(mock_ws_dir)

    r_slurm_ask = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "sbatch train.sh"}}, "cwd": cwd_str},
        mock_cfg_env,
    )
    check(r_slurm_ask.get("decision") == "force_ask", "PreToolUse gates Slurm sbatch when policy=force_ask")

    r_slurm_allow = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "sbatch slurm/hpcuser_ar_exp01.sbatch"}}, "cwd": cwd_str},
        mock_slurm_allow_env,
    )
    check(r_slurm_allow == {"decision": "allow"}, "PreToolUse allows sbatch when scheduler.slurm_submit_policy=allow")

    r_scancel_user = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "scancel -u labacct7"}}, "cwd": cwd_str},
        mock_slurm_allow_env,
    )
    check(r_scancel_user.get("decision") == "deny", "PreToolUse hard-blocks shared-UID `scancel -u`")

    r_scancel_raw = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "scancel 12345"}}, "cwd": cwd_str},
        mock_slurm_allow_env,
    )
    check(r_scancel_raw.get("decision") == "force_ask", "PreToolUse gates raw unverified `scancel <id>`")

    r_scancel_safe = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "python3 scripts/cluster_ctl.py slurm-cancel --job-id 12345"}}, "cwd": cwd_str},
        mock_slurm_allow_env,
    )
    check(r_scancel_safe == {"decision": "allow"}, "PreToolUse allows ownership-verified `cluster_ctl.py slurm-cancel`")

    prot_cfg = json.loads(Path(mock_slurm_allow_env["AUTO_RESEARCH_CLUSTER_CONFIG"]).read_text(encoding="utf-8"))
    prot_cfg["scheduler"]["protect_slurm_allocations"] = True
    prot_path = Path(mock_slurm_allow_env["AUTO_RESEARCH_CLUSTER_CONFIG"]).with_name("cluster.protect.json")
    prot_path.write_text(json.dumps(prot_cfg), encoding="utf-8")
    prot_env = {**mock_slurm_allow_env, "AUTO_RESEARCH_CLUSTER_CONFIG": str(prot_path)}
    for cancel_cmd in ("scancel 12345", "python3 scripts/cluster_ctl.py slurm-cancel --job-id 12345"):
        r_prot = run_json_hook(
            PRE_HOOK,
            {"toolCall": {"name": "run_command", "args": {"CommandLine": cancel_cmd}}, "cwd": cwd_str},
            prot_env,
        )
        check(r_prot.get("decision") == "deny", f"PreToolUse hard-blocks `{cancel_cmd}` when protect_slurm_allocations=true")

    perm_cfg = json.loads(Path(mock_slurm_allow_env["AUTO_RESEARCH_CLUSTER_CONFIG"]).read_text(encoding="utf-8"))
    perm_cfg["scheduler"]["protect_slurm_allocations"] = "permanent_only"
    perm_cfg["scheduler"]["protected_slurm_partitions"] = ["ai"]
    perm_cfg["scheduler"]["protected_slurm_job_ids"] = ["99001", "99002"]
    perm_cfg["scheduler"]["protected_slurm_env_patterns"] = ["slurm.permanent"]
    perm_path = Path(mock_slurm_allow_env["AUTO_RESEARCH_CLUSTER_CONFIG"]).with_name("cluster.perm_protect.json")
    perm_path.write_text(json.dumps(perm_cfg), encoding="utf-8")
    perm_env = {**mock_slurm_allow_env, "AUTO_RESEARCH_CLUSTER_CONFIG": str(perm_path)}
    for denied_perm_cmd in (
        "scancel 12345",
        "python3 scripts/cluster_ctl.py slurm-cancel --job-id 99001",
        "(source /opt/slurm.permanent/env.sh && python3 scripts/cluster_ctl.py slurm-cancel --job-id 12345)",
    ):
        r_perm_deny = run_json_hook(
            PRE_HOOK,
            {"toolCall": {"name": "run_command", "args": {"CommandLine": denied_perm_cmd}}, "cwd": cwd_str},
            perm_env,
        )
        check(r_perm_deny.get("decision") == "deny", f"PreToolUse permanent_only blocks `{denied_perm_cmd}`")
    r_perm_temp_ok = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "python3 scripts/cluster_ctl.py slurm-cancel --job-id 12345"}}, "cwd": cwd_str},
        perm_env,
    )
    check(r_perm_temp_ok == {"decision": "allow"}, "PreToolUse permanent_only allows non-protected temp `cluster_ctl.py slurm-cancel`")

    r_pkill_u = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "pkill -u labacct7 python"}}, "cwd": cwd_str},
        mock_cfg_env,
    )
    check(r_pkill_u.get("decision") == "deny", "PreToolUse hard-blocks shared-UID `pkill -u`")

    r_tmux_kill = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "tmux kill-server"}}, "cwd": cwd_str},
        mock_cfg_env,
    )
    check(r_tmux_kill.get("decision") == "deny", "PreToolUse hard-blocks unisolated `tmux kill-server`")

    r_systemd_user = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "systemctl --user restart foo.service"}}, "cwd": cwd_str},
        mock_cfg_env,
    )
    check(r_systemd_user.get("decision") == "deny", "PreToolUse hard-blocks shared `systemctl --user` mutations")

    r_outside_write = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "write_file", "args": {"Path": f"{outside_dir}/leak.txt"}}, "cwd": cwd_str},
        mock_cfg_env,
    )
    check(r_outside_write.get("decision") == "deny", "PreToolUse blocks write_file outside isolated workspace")

    r_reserve_stop = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "gpu_reserve_24h/control.sh stop --gpus 7"}}, "cwd": cwd_str},
        mock_cfg_env,
    )
    check(r_reserve_stop.get("decision") == "deny", "PreToolUse blocks control.sh stop")

    r_reserve_watch_all = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "gpu_reserve_24h/control.sh watch --all"}}, "cwd": cwd_str},
        mock_cfg_env,
    )
    check(r_reserve_watch_all.get("decision") == "deny", "PreToolUse blocks control.sh watch --all")

    for flags in ("release --gpus 7", "watch --gpus 7", "watch --consumer another --gpus 7"):
        guard = run_json_hook(
            PRE_HOOK,
            {"toolCall": {"name": "run_command", "args": {"CommandLine": "gpu_reserve_24h/control.sh " + flags}}, "cwd": cwd_str},
            mock_cfg_env,
        )
        check(guard.get("decision") == "deny", f"PreToolUse blocks unscoped or foreign action {flags}")

    r_reserve_claim_ok = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "gpu_reserve_24h/control.sh acquire --consumer auto_research --count 1"}}, "cwd": cwd_str},
        mock_cfg_env,
    )
    check(r_reserve_claim_ok == {"decision": "allow"}, "PreToolUse allows valid scoped broker acquisition")

    r_secret = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "cat .isolated-agy/mihomo/config.yaml"}}, "cwd": cwd_str},
        mock_cfg_env,
    )
    check(r_secret.get("decision") == "deny", "PreToolUse blocks printing isolated Mihomo subscription config")

    r_codex_full = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "hpcuser-codex exec -s danger-full-access 'hi'"}}, "cwd": cwd_str},
        mock_cfg_env,
    )
    with patch.dict(os.environ, mock_cfg_env):
        expected = "allow" if autonomous_tools() else "deny"
    check(r_codex_full.get("decision") == expected, "PreToolUse follows local Codex full-access consent")

    r_raw_write = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "write_file", "args": {"Path": f"{mock_raw_dir}/test.txt"}}, "cwd": cwd_str},
        mock_cfg_env,
    )
    check(r_raw_write.get("decision") == "deny", "PreToolUse blocks write_file on frozen_readonly_paths")

    r_safe_cmd = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "pytest -q"}}, "cwd": cwd_str},
        mock_cfg_env,
    )
    check(r_safe_cmd == {"decision": "allow"}, "PreToolUse explicitly returns {\"decision\": \"allow\"} on safe command")

    r_safe_write = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "write_file", "args": {"Path": f"{cwd_str}/ok.txt"}}, "cwd": cwd_str},
        mock_cfg_env,
    )
    check(r_safe_write == {"decision": "allow"}, "PreToolUse explicitly returns {\"decision\": \"allow\"} on safe in-workspace write")

    exp_dir = mock_ws_dir / "smoke_exp"
    init_res = subprocess.run(
        ["bash", str(INIT_SH), str(exp_dir), "Verify smoke pipeline"],
        capture_output=True,
        text=True,
        env={**LIVE_PROFILE.build_isolated_env(), **mock_cfg_env},
        timeout=15,
    )
    check(init_res.returncode == 0, "init_experiment.sh creates Git-backed experiment", init_res.stdout.splitlines()[0])

    s_inactive = run_json_hook(
        STOP_HOOK,
        {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "cwd": str(exp_dir)},
        mock_cfg_env,
    )
    check(s_inactive.get("decision") == "stop", "Stop hook allows stop when goal active=false")

    goal_path = exp_dir / "RESEARCH_GOAL.json"
    goal_cfg = json.loads(goal_path.read_text(encoding="utf-8"))
    goal_cfg["active"] = True
    goal_cfg["codex_collaboration"] = False
    goal_cfg["min_experiments"] = 1
    goal_path.write_text(json.dumps(goal_cfg, indent=2), encoding="utf-8")

    s_unmet = run_json_hook(
        STOP_HOOK,
        {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "cwd": str(exp_dir)},
        mock_cfg_env,
    )
    check(s_unmet.get("decision") == "continue", "Stop hook re-enters loop when active goal is unmet")

    s_loop_guard = run_json_hook(
        STOP_HOOK,
        {"terminationReason": "NO_TOOL_CALL", "continuationActive": True, "cwd": str(exp_dir)},
        mock_cfg_env,
    )
    check(s_loop_guard.get("decision") == "stop", "Stop hook honors continuationActive loop guard")

    log_res = subprocess.run(
        [
            PYTHON_BIN,
            str(LOG_PY),
            "--project-dir",
            str(exp_dir),
            "--exp-id",
            "exp00",
            "--hypothesis",
            "Baseline check",
            "--metric",
            "acc=90.0%",
            "--decision",
            "baseline",
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    check(log_res.returncode == 0, "log_experiment.py records trial into EXPERIMENTS.tsv")

    goal_cfg["completed"] = True
    goal_path.write_text(json.dumps(goal_cfg, indent=2), encoding="utf-8")
    s_done = run_json_hook(
        STOP_HOOK,
        {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "cwd": str(exp_dir)},
        mock_cfg_env,
    )
    check(s_done.get("decision") == "stop", "Stop hook allows stop once completed=true")


def test_workflow_outputs(project: Path) -> None:
    """Run the dynamic scripts with deterministic local substitutes for the agent API."""
    def run_workflow(name: str, **options):
        path = HUB / "workflows" / (name + ".py")
        script = compile(path.read_text(encoding="utf-8"), str(path), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
        output = []
        scope = {
            "args": {"project_dir": str(project), **options}, "WORKSPACES": [str(project)],
            "phase": lambda _: None, "log": lambda _: None, "print": output.append,
        }
        with patch.object(sys, "path", sys.path.copy()), patch.dict(os.environ, AUTO_RESEARCH_HOME=str(HUB)):
            pending = eval(script, scope)
            if asyncio.iscoroutine(pending):
                asyncio.run(pending)
        return json.loads(output[-1])

    # Both v3 workflow wrappers use the same scheduler as the CLI. Never dispatch from a self-check.
    expected = json.loads(subprocess.check_output(
        [PYTHON_BIN, str(HUB / "scripts/hypothesis_ctl.py"), "next-wave", "--project-dir", str(project)],
        text=True,
    ))
    for name in ("evolutionary_discovery_wave", "dual_hypothesis_tournament"):
        check(run_workflow(name, generate=False) == expected, f"{name} matches the scheduler preview")
    import review_evidence as review
    result = run_workflow("ablation_attribution_critic", claims=[{"claim": "unverified"}])
    check(result["verdict"] == "narrow_or_uncertain", "Incomplete controls cannot establish attribution")
    with patch.object(review, "peer", return_value={"status": "pending"}) as peer:
        check(run_workflow("peer_review_rebuttal_loop") == {"status": "pending"} and peer.called,
              "Peer review workflow uses the host receipt verifier")
    (project / review.PEER).write_text(json.dumps({"avg_score": 10, "outcome": "sufficient"}))
    check(bool(review.check(project, {"quality_gates": {"require_peer_review": True}})),
          "Unverified review JSON cannot pass a gate")


def test_v2_scientist_two_and_live_v1_migration(mock_cfg_env: dict[str, str], mock_ws: Path) -> None:
    lock_py = HUB / "scripts" / "lock_eval_protocol.py"
    hyp_py = HUB / "scripts" / "hypothesis_ctl.py"
    audit_py = HUB / "scripts" / "integrity_audit.py"
    mig_py = HUB / "scripts" / "migrate_v3.py"

    for wf in ("dual_hypothesis_tournament.py", "evolutionary_discovery_wave.py", "ablation_attribution_critic.py", "peer_review_rebuttal_loop.py"):
        wf_path = HUB / "workflows" / wf
        compile(wf_path.read_text(encoding="utf-8"), str(wf_path), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
        check(wf_path.is_file(), f"Workflow top-level async AST verified: {wf}")

    with tempfile.TemporaryDirectory(prefix="ar_v2_", dir=mock_ws) as tmp:
        outside = mock_ws.parent / "other_labmate_dir"
        unsafe = mock_ws / "external_link"
        unsafe.symlink_to(outside, target_is_directory=True)
        for script, subcmd in ((hyp_py, ["next-wave"]), (lock_py, ["lock"]), (audit_py, []),
                               (mig_py, []), (LOG_PY, ["--summary"])):
            blocked = subprocess.run([PYTHON_BIN, str(script), *subcmd, "--project-dir", str(unsafe)],
                                     capture_output=True, text=True)
            check(blocked.returncode != 0 and "outside isolated workspace" in blocked.stderr,
                  f"{script.name} rejects symlink outside the configured root")
        rejected = subprocess.run(["bash", str(INIT_SH), str(Path(tmp) / "unsafe"), "--data-disk", str(unsafe)],
                                  capture_output=True, text=True)
        check(rejected.returncode != 0 and not (outside / "unsafe").exists(),
              "init_experiment.sh rejects out-of-workspace data disk before creating files")

        # --- Part A: Full v2 ScientistTwo lifecycle (Eval Lock + Hypothesis Tree + CoE Integrity Audit + Quality Gate) ---
        p_v2 = Path(tmp) / "v2_proj"
        subprocess.run(["bash", str(INIT_SH), str(p_v2), "Test v2 pipeline"], check=True, capture_output=True, text=True)
        check((p_v2 / "HYPOTHESIS_TREE.json").is_file() and (p_v2 / "CANONICAL_STORYLINE.md").is_file(), "init_experiment.sh creates v2 HYPOTHESIS_TREE & CANONICAL_STORYLINE")

        # 1. Eval protocol lock & PreToolUse I2 block
        eval_script = p_v2 / "scripts" / "eval_harness.py"
        eval_script.write_text("print('score=0.95')\n", encoding="utf-8")
        r_lk = subprocess.run(
            [PYTHON_BIN, str(lock_py), "lock", "--project-dir", str(p_v2), "--files", "scripts/eval_harness.py"],
            capture_output=True,
            text=True,
        )
        check(r_lk.returncode == 0, "lock_eval_protocol.py locks evaluation script")

        g_edit = run_json_hook(
            PRE_HOOK,
            {"toolCall": {"name": "edit_file", "args": {"Path": str(eval_script)}}, "cwd": str(p_v2)},
            mock_cfg_env,
        )
        check(g_edit.get("decision") == "deny", "PreToolUse blocks editing locked evaluation script (CoE I2)")

        g_rm = run_json_hook(
            PRE_HOOK,
            {"toolCall": {"name": "run_command", "args": {"CommandLine": "rm scripts/eval_harness.py"}}, "cwd": str(p_v2)},
            mock_cfg_env,
        )
        check(g_rm.get("decision") == "deny", "PreToolUse blocks shell mutation of locked evaluation script (CoE I2)")

        # Both the direct CLI and dynamic workflows must honor the active goal and budget.
        cmd = [PYTHON_BIN, str(hyp_py), "next-wave", "--project-dir", str(p_v2)]
        preview = json.loads(subprocess.check_output(cmd, text=True))
        check(preview["action"] == "closed" and not preview["candidates"], "No wave on inactive goals")
        tree = p_v2 / "HYPOTHESIS_TREE.json"
        goal = p_v2 / "RESEARCH_GOAL.json"
        old_tree, old_goal = tree.read_text(), goal.read_text()
        tree.write_text(json.dumps(dict(json.loads(old_tree), max_evolution_rounds=0)))
        goal.write_text(json.dumps(dict(json.loads(old_goal), active=True, codex_collaboration=False)))
        exhausted = json.loads(subprocess.check_output(cmd, text=True))
        check(exhausted["action"] == "stop" and exhausted["budget"]["rounds"] == 0,
              "Zero exploration budget prevents new designs")
        tree.write_text(old_tree)
        goal.write_text(old_goal)

        # 3. 4-Pillar CoE Integrity Audit & Quality-Gated Stop Hook
        subprocess.run([PYTHON_BIN, str(LOG_PY), "--project-dir", str(p_v2), "--exp-id", "exp00_base", "--tier", "baseline_full", "--hypothesis", "Base", "--metric", "f1=0.80", "--decision", "baseline"], check=True, capture_output=True)
        subprocess.run([PYTHON_BIN, str(LOG_PY), "--project-dir", str(p_v2), "--exp-id", "exp01_win", "--tier", "full", "--hypothesis", "Win", "--metric", "f1=0.88", "--decision", "good"], check=True, capture_output=True)

        goal_p2 = p_v2 / "RESEARCH_GOAL.json"
        g2 = json.loads(goal_p2.read_text(encoding="utf-8"))
        g2["active"] = True
        g2["codex_collaboration"] = False
        g2["completed"] = True  # Premature completion attempt while CoE audit hasn't passed!
        g2["min_experiments"] = 1
        g2["quality_gates"]["require_integrity_audit"] = True
        goal_p2.write_text(json.dumps(g2, indent=2), encoding="utf-8")

        s_premature = run_json_hook(STOP_HOOK, {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "cwd": str(p_v2)}, mock_cfg_env)
        check(s_premature.get("decision") == "continue", "Stop hook blocks premature completed=true when CoE integrity audit is missing")

        # Test undefined citation catch (I3)
        (p_v2 / "paper" / "main.tex").write_text(r"\documentclass{article}\begin{document}See \cite{missing2026ref}.\end{document}", encoding="utf-8")
        (p_v2 / "paper" / "refs.bib").write_text("@article{real2025ref, title={Test}, author={Doe}, year={2025}}\n", encoding="utf-8")
        r_aud_fail = subprocess.run([PYTHON_BIN, str(audit_py), "--project-dir", str(p_v2)], capture_output=True, text=True)
        check(
            r_aud_fail.returncode == 2 and "Undefined BibTeX" in r_aud_fail.stdout,
            "integrity_audit.py catches undefined BibTeX citation keys (CoE I3)",
            r_aud_fail.stderr.strip(),
        )

        # Fix citation & add valid method-code alignment (I4)
        (p_v2 / "paper" / "main.tex").write_text(r"\documentclass{article}\begin{document}See \cite{real2025ref}.\end{document}", encoding="utf-8")
        (p_v2 / "src" / "model.py").write_text("def forward(x):\n    return x * 2\n", encoding="utf-8")
        (p_v2 / "runs").mkdir(exist_ok=True)
        (p_v2 / "runs" / "method_code_alignment.json").write_text(
            json.dumps({"aligned": True, "discrepancies": [], "mappings": [{"claim": "Eq 1", "file": "src/model.py", "start_line": 1, "end_line": 2}]}),
            encoding="utf-8",
        )
        r_aud_ok = subprocess.run([PYTHON_BIN, str(audit_py), "--project-dir", str(p_v2), "--require-eval-lock", "--require-alignment-file"], capture_output=True, text=True)
        check(r_aud_ok.returncode == 0, "integrity_audit.py passes all 4 CoE pillars once citations, eval-lock, and code alignment match",
              r_aud_ok.stderr.strip())

        s_verified = run_json_hook(STOP_HOOK, {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "cwd": str(p_v2)}, mock_cfg_env)
        check(s_verified.get("decision") == "stop", "Stop hook allows completion once 4-pillar CoE Integrity Audit passes")

        # Exercise all quality gates together using persisted workflow reports.
        test_workflow_outputs(p_v2)
        g2["quality_gates"].update(require_eval_lock_verify=True, require_ablation_attribution=True,
                                   require_peer_review=True, min_review_score=8.0)
        g2["min_full_good_experiments"] = 0
        payload = {"terminationReason": "NO_TOOL_CALL", "cwd": str(p_v2)}
        goal_p2.write_text(json.dumps(g2))
        stale = run_json_hook(STOP_HOOK, payload, mock_cfg_env)
        check(stale["decision"] == "continue" and "stale evidence" in stale["reason"],
              "Changing acceptance criteria invalidates previous audit evidence")

        def renew_audit():
            subprocess.run([PYTHON_BIN, str(audit_py), "--project-dir", str(p_v2),
                            "--require-eval-lock", "--require-alignment-file"], check=True, capture_output=True)

        renew_audit()
        check(run_json_hook(STOP_HOOK, payload, mock_cfg_env)["decision"] == "continue",
              "Unsupported claims and unverified reviews block completion")
        g2["quality_gates"].update(require_ablation_attribution=False, require_peer_review=False)
        goal_p2.write_text(json.dumps(g2))
        renew_audit()
        check(run_json_hook(STOP_HOOK, payload, mock_cfg_env)["decision"] == "stop",
              "Only required gates apply after the audit is renewed")
        g2["min_experiments"] = 3
        g2["conversation_id"] = "test-research"
        goal_p2.write_text(json.dumps(g2))
        check(run_json_hook(STOP_HOOK, {**payload, "conversationId": "test-research"}, mock_cfg_env)["decision"] == "continue",
              "V2 completion requires the minimum trial count")
        check(run_json_hook(STOP_HOOK, {**payload, "conversationId": "another"}, mock_cfg_env)["decision"] == "stop",
              "Another session cannot pick up a goal bound to this research session")
        g2["min_experiments"] = 1
        goal_p2.write_text(json.dumps(g2))
        payload["conversationId"] = "test-research"
        eval_script.write_text("print('changed after audit')\n")
        check(run_json_hook(STOP_HOOK, payload, mock_cfg_env)["decision"] == "continue",
              "Stop rechecks locked hashes even after a passing report")

        # Legacy data is imported once. There is no legacy scheduling or write path.
        p_v1=Path(tmp)/"import"
        p_v1.mkdir()
        ledger=p_v1/"EXPERIMENTS.tsv"
        original="timestamp\texp_id\tgit_sha\tactor\thypothesis\tconfig_summary\tprimary_metric\tguardrail_metrics\tdecision\tnotes\n2026-01-01\te01\t123\tcarbon\th\tcfg\tm=1\tok\tkeep\tnotes\n"
        ledger.write_text(original)
        (p_v1/"RESEARCH_GOAL.json").write_text(json.dumps({"active":True,"completed":True}))
        cmd=[PYTHON_BIN,str(mig_py),"--project-dir",str(p_v1)]
        preview=json.loads(subprocess.check_output(cmd))
        check(ledger.read_text()==original,"Migration preview leaves old project intact")
        report=json.loads(subprocess.check_output(cmd+["--apply",preview["token"]]))
        check(report["restored_copy_verified"] and (Path(report["backup"])/ledger.name).read_text()==original,"Rehearsed backup restores old bytes")
        check(len(ledger.read_text().splitlines()[1].split("\t"))==13,"Imported 13-column ledger")


def main() -> int:
    print(f"=== Auto Research Infrastructure Self-Check (v{VERSION} ScientistTwo / Shared-HPC & Portable) ===")
    with tempfile.TemporaryDirectory(prefix="ar_cfg_", dir=str(TMP_BASE)) as tmp:
        tmp_path = Path(tmp)
        mock_ws = tmp_path / "hpcuser_mock_ws"
        mock_raw = mock_ws / "frozen_raw"
        outside_dir = tmp_path / "other_labmate_dir"
        mock_ws.mkdir(parents=True, exist_ok=True)
        mock_raw.mkdir(parents=True, exist_ok=True)
        outside_dir.mkdir(parents=True, exist_ok=True)

        base_cfg = {
            "isolation": {
                "enabled": True,
                "owner_tag": "hpcuser",
                "workspace_root": str(mock_ws),
                "agy_root": str(LIVE_PROFILE.agy_root),
                "bin_dir": str(LIVE_PROFILE.personal_bin_dir),
                "codex_home": str(LIVE_PROFILE.codex_home),
                "enforce_write_boundary": True,
                "allowed_write_roots": [str(mock_ws)],
                "tmux_socket_name": "hpcuser_ar",
                "use_node_local_sqlite": True,
                "stage_codex_binary_to_local_disk": False,
                "node_local_base": str(mock_ws / "node_local"),
            },
            "scheduler": {
                "mode": "slurm",
                "slurm_submit_policy": "force_ask",
                "job_name_prefix": "hpcuser_ar_",
                "default_partition": "temp",
                "compute_nodes_offline": True,
                "compute_ramdisk_root": "/dev/shm",
            },
            "nodes": {
                "local": {"ip": "127.0.0.1", "user": "hpcuser", "home": str(mock_ws), "disks": [str(mock_ws)]}
            },
            "frozen_readonly_paths": [str(mock_raw)],
            "gpu_auto_reserve": {"service_name": "gpu-auto-reserve.service"},
            "local_mihomo": {
                "daemon_mode": "supervisor",
                "conf_dir": str(mock_ws / ".mihomo"),
                "proxy_port": 28432,
                "ctrl_port": 28433,
                "fallback_tunnel_port": 18432,
            },
        }
        cfg_ask = tmp_path / "cluster.ask.json"
        cfg_ask.write_text(json.dumps(base_cfg), encoding="utf-8")

        allow_cfg = json.loads(json.dumps(base_cfg))
        allow_cfg["scheduler"]["slurm_submit_policy"] = "allow"
        cfg_allow = tmp_path / "cluster.allow.json"
        cfg_allow.write_text(json.dumps(allow_cfg), encoding="utf-8")

        env_ask = {"AR_STATE_HOME": str(mock_ws / "private"), "AUTO_RESEARCH_CLUSTER_CONFIG": str(cfg_ask), "CODEX_BIN": LIVE_PROFILE.resolve_codex_native_bin()}
        env_allow = {"AR_STATE_HOME": str(mock_ws / "private"), "AUTO_RESEARCH_CLUSTER_CONFIG": str(cfg_allow)}

        test_isolation_and_binaries()
        test_mcp_protocol_and_isolation(env_ask, str(mock_raw), str(outside_dir))
        test_cluster_slurm_and_proxy_clis(env_allow, str(mock_raw), mock_ws)
        test_hooks_and_project_lifecycle(env_ask, env_allow, str(mock_raw), mock_ws, str(outside_dir))
        with patch.dict(os.environ, {**LIVE_PROFILE.build_isolated_env(), **env_ask}):
            test_v2_scientist_two_and_live_v1_migration(env_ask, mock_ws)

    print(f"=== ALL {PASS_COUNT} CHECKS PASSED ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
