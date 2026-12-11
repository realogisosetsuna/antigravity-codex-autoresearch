#!/usr/bin/env python3
"""End-to-end verification suite for Auto Research Hub."""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

HUB = Path(os.environ.get("AUTO_RESEARCH_HOME") or Path(__file__).resolve().parents[1]).resolve()
USER_HOME = Path.home().resolve()
PLUGIN_DIR = HUB / "plugins" / "auto-research"
MCP_SCRIPT = HUB / "mcp" / "codex_astra_mcp.py"
PRE_HOOK = HUB / "hooks" / "pre_tool_guard.py"
STOP_HOOK = HUB / "hooks" / "stop_goal_gate.py"
INIT_SH = HUB / "scripts" / "init_experiment.sh"
LOG_PY = HUB / "scripts" / "log_experiment.py"
CLUSTER_CTL = HUB / "scripts" / "cluster_ctl.py"
MIHOMO_SETUP = HUB / "proxy" / "setup_local_mihomo.py"
LAUNCHER = HUB / "bin" / "agy-research"
PYTHON_BIN = shutil.which("/usr/bin/python3") or sys.executable


def check(cond: bool, label: str, detail: str = "") -> None:
    if not cond:
        print(f"[FAIL] {label}" + (f": {detail}" if detail else ""))
        raise AssertionError(label)
    print(f"[ OK ] {label}" + (f" ({detail})" if detail else ""))


def ensure_plugin_rendered() -> None:
    for stem in ("mcp_config", "hooks"):
        tpl = HUB / "templates" / "plugin" / f"{stem}.template.json"
        dst = PLUGIN_DIR / f"{stem}.json"
        if tpl.is_file() and not dst.is_file():
            dst.write_text(
                tpl.read_text(encoding="utf-8")
                .replace("{{HUB_ROOT}}", str(HUB))
                .replace("{{PYTHON_BIN}}", PYTHON_BIN),
                encoding="utf-8",
            )


def run_json_hook(script: Path, payload: dict, extra_env: dict[str, str] | None = None) -> dict:
    env = os.environ.copy()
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


def test_binaries_and_plugin() -> None:
    ensure_plugin_rendered()
    agy = shutil.which("agy") or str(USER_HOME / ".local" / "bin" / "agy")
    codex = shutil.which("codex") or str(USER_HOME / ".local" / "bin" / "codex")
    check(os.path.isfile(agy) and os.access(agy, os.X_OK), "agy binary executable", agy)
    check(os.path.isfile(codex) and os.access(codex, os.X_OK), "codex binary executable", codex)

    launcher_txt = LAUNCHER.read_text(encoding="utf-8")
    check("SANDBOXED=0" in launcher_txt and '{"enableTerminalSandbox":false}' in launcher_txt, "agy-research defaults to unsandboxed SSH/GPU/network")

    mcp_cfg = json.loads((PLUGIN_DIR / "mcp_config.json").read_text(encoding="utf-8"))
    srv_map = mcp_cfg.get("mcpServers", {})
    t_sec = (srv_map.get("astra") or srv_map.get("auto-research-codex") or {}).get("timeoutSeconds", 0)
    check(int(t_sec) >= 1800, "mcp_config.json sets timeoutSeconds >= 1800 (prevents 3m0s cutoff)", f"timeoutSeconds={t_sec}")

    res = subprocess.run(
        [agy, "plugin", "validate", "--strict", str(PLUGIN_DIR)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    check(
        res.returncode == 0,
        "agy plugin validate --strict",
        (res.stdout + " " + res.stderr).strip(),
    )


def test_mcp_protocol_and_ultra_default(mock_cfg_env: dict[str, str], mock_raw_dir: str) -> None:
    sys.path.insert(0, str(HUB / "mcp"))
    # Exercise the shipped defaults even when the caller has personal overrides.
    with patch.dict(os.environ, mock_cfg_env):
        for key in ("ASTRA_MODEL", "ASTRA_REASONING_EFFORT", "ASTRA_ALLOW_SHORT_TIMEOUT"):
            os.environ.pop(key, None)
        import codex_astra_mcp as mcp_mod

        check(mcp_mod.run_settings({}) == ("gpt-6.3-astra", "ultra", 2400, 2400), "MCP Astra defaults")
        check(mcp_mod.clamp_timeout(120, "ultra") >= 1800, "Ultra timeout floor")
        check(mcp_mod.clamp_wait_sec(7200, 0) < 3600, "MCP wait fits the transport timeout")
        check(mcp_mod.clamp_timeout(900, "persistent") == 900, "Persistent respects a shorter budget")
        check(mcp_mod.clamp_timeout(9000, "persistent") == 7200, "Persistent budget is bounded")
        for profile in ("astra-ro", "astra-code"):
            cfg = (HUB / "codex_profiles" / f"{profile}.toml").read_text()
            check(f'model = "{mcp_mod.DEFAULT_MODEL}"' in cfg and
                  f'model_reasoning_effort = "{mcp_mod.DEFAULT_EFFORT}"' in cfg, f"{profile} matches MCP")

        # Inspect actual CLI arguments without starting Codex or consuming quota.
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(mcp_mod, "check_git_state", return_value=(True, True)), \
                patch.object(mcp_mod, "start_codex_job") as launch, \
                patch.object(mcp_mod, "await_job_with_progress", return_value=("pending", False)) as wait, \
                patch.object(tempfile, "mkdtemp", return_value=tmp):
            launch.return_value.done_event.is_set.return_value = False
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
                        cmd[cmd.index("-m") + 1] == "gpt-6.3-astra"
                        and f'model_reasoning_effort="{effort}"' in cmd
                        and call["timeout_sec"] == (7200 if override else 2400)
                        and wait.call_args.args[1] == (0 if override else 2400)
                        and call["sandbox_label"] == ("workspace-write+worktree" if name == "astra_code" else "read-only"),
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
                "clientInfo": {"name": "self-check", "version": "1.3"},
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
    ]
    stdin_data = "\n".join(json.dumps(r) for r in requests) + "\n"
    env = os.environ.copy()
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
    check(len(lines) == 3, "MCP responses count (notification produces no reply)", f"got {len(lines)}")
    by_id = {m["id"]: m for m in lines if "id" in m}
    tools = by_id[2]["result"]["tools"]
    tool_names = [t["name"] for t in tools]
    check(
        tool_names == ["astra_consult", "astra_code", "astra_resume", "astra_review", "astra_wait"],
        "MCP tools/list exposes all 5 Astra tools (including astra_wait)",
        ",".join(tool_names),
    )
    for t in tools:
        if t["name"] == "astra_wait":
            continue
        props=t["inputSchema"]["properties"]
        check(set(props["context_profile"]["enum"]) == {"auto","inherit","standard","extended"}
              and "context_budget" in props, f"{t['name']} exposes optional window settings")
        effort_schema = t["inputSchema"]["properties"]["reasoning_effort"]
        check(effort_schema["default"] == "ultra" and {"ultra", "persistent"} <= set(effort_schema["enum"])
              and "gpt-6.3-astra" in t["description"], f"{t['name']} advertises 6.3 Ultra + Persistent")
    check(by_id[3]["result"]["isError"] is True, "MCP blocks writes to configured frozen_readonly_paths")


def test_cluster_and_proxy_clis(mock_cfg_env: dict[str, str], mock_raw_dir: str) -> None:
    res_help = subprocess.run(
        [PYTHON_BIN, str(CLUSTER_CTL), "--help"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    check(res_help.returncode == 0 and "recommend-gpus" in res_help.stdout, "cluster_ctl.py CLI ready")

    env = os.environ.copy()
    env.update(mock_cfg_env)
    res_forbid = subprocess.run(
        [
            PYTHON_BIN,
            str(CLUSTER_CTL),
            "sync",
            "--src",
            "/tmp",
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

    res_mihomo = subprocess.run(
        [PYTHON_BIN, str(MIHOMO_SETUP), "setup", "--help"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    check(res_mihomo.returncode == 0 and "--prompt-url" in res_mihomo.stdout, "setup_local_mihomo.py CLI ready")


def test_hooks_and_project_lifecycle(mock_cfg_env: dict[str, str], mock_raw_dir: str) -> None:
    r_slurm = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "sbatch train.sh"}}, "cwd": "/tmp"},
        mock_cfg_env,
    )
    check(r_slurm.get("decision") == "force_ask", "PreToolUse gates Slurm sbatch with force_ask")

    r_reserve_stop = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "gpu_reserve_24h/control.sh stop --gpus 7"}}, "cwd": "/tmp"},
        mock_cfg_env,
    )
    check(r_reserve_stop.get("decision") == "deny", "PreToolUse blocks control.sh stop")

    r_reserve_watch_all = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "gpu_reserve_24h/control.sh watch --all"}}, "cwd": "/tmp"},
        mock_cfg_env,
    )
    check(r_reserve_watch_all.get("decision") == "deny", "PreToolUse blocks control.sh watch --all")

    for flags in ("release --gpus 7", "watch --gpus 7", "watch --consumer another --gpus 7"):
        guard = run_json_hook(
            PRE_HOOK,
            {"toolCall": {"name": "run_command", "args": {"CommandLine": "gpu_reserve_24h/control.sh " + flags}}, "cwd": "/tmp"},
            mock_cfg_env,
        )
        check(guard.get("decision") == "deny", f"PreToolUse blocks unscoped or foreign action {flags}")

    r_reserve_claim_ok = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "gpu_reserve_24h/control.sh acquire --consumer auto_research --count 1"}}, "cwd": "/tmp"},
        mock_cfg_env,
    )
    check(r_reserve_claim_ok == {"decision": "allow"}, "PreToolUse allows valid scoped broker acquisition")

    r_secret = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "cat ~/agent.md"}}, "cwd": "/tmp"},
        mock_cfg_env,
    )
    check(r_secret.get("decision") == "deny", "PreToolUse blocks printing agent.md")

    r_codex_unsafe = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "codex exec -s danger-full-access 'hi'"}}, "cwd": "/tmp"},
        mock_cfg_env,
    )
    check(r_codex_unsafe.get("decision") == "deny", "PreToolUse blocks codex danger-full-access")

    r_raw_write = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "write_file", "args": {"Path": f"{mock_raw_dir}/test.txt"}}, "cwd": "/tmp"},
        mock_cfg_env,
    )
    check(r_raw_write.get("decision") == "deny", "PreToolUse blocks write_file on frozen_readonly_paths")

    r_safe_cmd = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "run_command", "args": {"CommandLine": "pytest -q"}}, "cwd": "/tmp"},
        mock_cfg_env,
    )
    check(r_safe_cmd == {"decision": "allow"}, "PreToolUse explicitly returns {\"decision\": \"allow\"} on safe command")

    r_safe_write = run_json_hook(
        PRE_HOOK,
        {"toolCall": {"name": "write_file", "args": {"Path": "/tmp/ok.txt"}}, "cwd": "/tmp"},
        mock_cfg_env,
    )
    check(r_safe_write == {"decision": "allow"}, "PreToolUse explicitly returns {\"decision\": \"allow\"} on safe write_file")

    with tempfile.TemporaryDirectory(prefix="ar_smoke_") as tmp:
        exp_dir = Path(tmp) / "smoke_exp"
        init_res = subprocess.run(
            ["bash", str(INIT_SH), str(exp_dir), "Verify smoke pipeline"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        check(init_res.returncode == 0, "init_experiment.sh creates Git-backed experiment", init_res.stdout.splitlines()[0])

        s_inactive = run_json_hook(
            STOP_HOOK,
            {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "cwd": str(exp_dir)},
        )
        check(s_inactive.get("decision") == "stop", "Stop hook allows stop when goal active=false")

        goal_path = exp_dir / "RESEARCH_GOAL.json"
        goal_cfg = json.loads(goal_path.read_text(encoding="utf-8"))
        goal_cfg["active"] = True
        goal_cfg["min_experiments"] = 1
        goal_path.write_text(json.dumps(goal_cfg, indent=2), encoding="utf-8")

        s_unmet = run_json_hook(
            STOP_HOOK,
            {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "cwd": str(exp_dir)},
        )
        check(s_unmet.get("decision") == "continue", "Stop hook re-enters loop when active goal is unmet")

        s_loop_guard = run_json_hook(
            STOP_HOOK,
            {"terminationReason": "NO_TOOL_CALL", "continuationActive": True, "cwd": str(exp_dir)},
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
        )
        check(s_done.get("decision") == "stop", "Stop hook allows stop once completed=true")


def test_v2_scientist_two_and_live_v1_migration(mock_cfg_env: dict[str, str]) -> None:
    lock_py = HUB / "scripts" / "lock_eval_protocol.py"
    hyp_py = HUB / "scripts" / "hypothesis_ctl.py"
    audit_py = HUB / "scripts" / "integrity_audit.py"
    mig_py = HUB / "scripts" / "migrate_project_v2.py"

    for wf in ("dual_hypothesis_tournament.py", "evolutionary_discovery_wave.py", "ablation_attribution_critic.py", "peer_review_rebuttal_loop.py"):
        wf_path = HUB / "workflows" / wf
        compile(wf_path.read_text(encoding="utf-8"), str(wf_path), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
        check(wf_path.is_file(), f"Workflow top-level async AST verified: {wf}")

    with tempfile.TemporaryDirectory(prefix="ar_v2_") as tmp:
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

        # 2. Dual-pool hypothesis tree & max_engineer_rounds=2 auto-prune
        subprocess.run([PYTHON_BIN, str(hyp_py), "add-seed", "--project-dir", str(p_v2), "--id", "seed_low", "--title", "Low", "--hypothesis", "H low", "--novelty", "6.0"], check=True, capture_output=True)
        subprocess.run([PYTHON_BIN, str(hyp_py), "add-seed", "--project-dir", str(p_v2), "--id", "seed_top", "--title", "Top", "--hypothesis", "H top", "--novelty", "9.4"], check=True, capture_output=True)
        subprocess.run([PYTHON_BIN, str(hyp_py), "add-evolved", "--project-dir", str(p_v2), "--id", "evol_01", "--round", "1", "--title", "Ev1", "--hypothesis", "H ev", "--rationale", "Fix variance"], check=True, capture_output=True)
        nw = json.loads(subprocess.check_output([PYTHON_BIN, str(hyp_py), "next-wave", "--project-dir", str(p_v2)], text=True))
        picked_ids = [c["id"] for c in nw["candidates"]]
        check(picked_ids == ["evol_01", "seed_top"], "hypothesis_ctl.py schedules balanced 1-evolved + top-novelty-seed wave", ",".join(picked_ids))

        for _ in range(3):
            subprocess.run(
                [PYTHON_BIN, str(hyp_py), "verdict", "--project-dir", str(p_v2), "--id", "seed_low", "--verdict", "engineer", "--feedback", "tune lr"],
                check=True,
                capture_output=True,
            )
        tree_after = json.loads((p_v2 / "HYPOTHESIS_TREE.json").read_text(encoding="utf-8"))
        low_item = next(x for x in tree_after["seed_pool"] if x["id"] == "seed_low")
        check(low_item["status"] == "bad", "hypothesis_ctl.py auto-prunes candidate exceeding max_engineer_rounds=2")

        # 3. 4-Pillar CoE Integrity Audit & Quality-Gated Stop Hook
        subprocess.run([PYTHON_BIN, str(LOG_PY), "--project-dir", str(p_v2), "--exp-id", "exp00_base", "--tier", "baseline_full", "--hypothesis", "Base", "--metric", "f1=0.80", "--decision", "baseline"], check=True, capture_output=True)
        subprocess.run([PYTHON_BIN, str(LOG_PY), "--project-dir", str(p_v2), "--exp-id", "exp01_win", "--tier", "full", "--hypothesis", "Win", "--metric", "f1=0.88", "--decision", "good"], check=True, capture_output=True)

        goal_p2 = p_v2 / "RESEARCH_GOAL.json"
        g2 = json.loads(goal_p2.read_text(encoding="utf-8"))
        g2["active"] = True
        g2["completed"] = True  # Premature completion attempt while CoE audit hasn't passed!
        g2["min_experiments"] = 1
        g2["quality_gates"]["require_integrity_audit"] = True
        goal_p2.write_text(json.dumps(g2, indent=2), encoding="utf-8")

        s_premature = run_json_hook(STOP_HOOK, {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "cwd": str(p_v2)})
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
        check(r_aud_ok.returncode == 0, "integrity_audit.py passes all 4 CoE pillars once citations, eval-lock, and code alignment match")

        s_verified = run_json_hook(STOP_HOOK, {"terminationReason": "NO_TOOL_CALL", "continuationActive": False, "cwd": str(p_v2)})
        check(s_verified.get("decision") == "stop", "Stop hook allows completion once 4-pillar CoE Integrity Audit passes")

        # --- Part B: Zero-Disruption Live v1 Project Backward Compatibility & Migration ---
        p_v1 = Path(tmp) / "live_v1_proj"
        p_v1.mkdir(parents=True)
        v1_hdr = "timestamp\texp_id\tgit_sha\tactor\thypothesis\tconfig_summary\tprimary_metric\tguardrail_metrics\tdecision\tnotes\n"
        v1_row = "2026-12-01T10:00:00\texp01_base\tabc1234\tcarbon\tBaseline probe\tcfg\twer=4.2%\tsim=0.72\tbaseline\tInitial\n"
        (p_v1 / "EXPERIMENTS.tsv").write_text(v1_hdr + v1_row, encoding="utf-8")
        subprocess.run(
            [PYTHON_BIN, str(LOG_PY), "--project-dir", str(p_v1), "--exp-id", "exp02_loo_ablation", "--tier", "ablation", "--hypothesis", "LOO test", "--metric", "wer=3.8%", "--decision", "keep"],
            check=True,
            capture_output=True,
        )
        v1_lines = (p_v1 / "EXPERIMENTS.tsv").read_text(encoding="utf-8").strip().splitlines()
        check(all(len(ln.split("\t")) == 10 for ln in v1_lines), "log_experiment.py preserves exact 10-column schema on live v1 EXPERIMENTS.tsv")

        r_mig_live = subprocess.run([PYTHON_BIN, str(mig_py), "--project-dir", str(p_v1)], capture_output=True, text=True)
        check(
            r_mig_live.returncode == 0
            and (p_v1 / "CANONICAL_STORYLINE.md").is_file()
            and len((p_v1 / "EXPERIMENTS.tsv").read_text(encoding="utf-8").splitlines()[0].split("\t")) == 10,
            "migrate_project_v2.py creates v2 convergence scaffolds without mutating live 10-col EXPERIMENTS.tsv",
        )

        r_mig_upg = subprocess.run([PYTHON_BIN, str(mig_py), "--project-dir", str(p_v1), "--upgrade-tsv"], capture_output=True, text=True)
        upg_lines = (p_v1 / "EXPERIMENTS.tsv").read_text(encoding="utf-8").strip().splitlines()
        check(
            r_mig_upg.returncode == 0 and (p_v1 / "EXPERIMENTS.v1.bak.tsv").is_file() and all(len(ln.split("\t")) == 13 for ln in upg_lines),
            "migrate_project_v2.py --upgrade-tsv losslessly upgrades 10-col TSV to 13-col v2 with backup",
        )


def main() -> int:
    print("=== Auto Research Infrastructure Self-Check (v2.0 ScientistTwo-Enhanced) ===")
    with tempfile.TemporaryDirectory(prefix="ar_cfg_") as tmp:
        mock_raw = Path(tmp) / "mock_frozen_raw"
        mock_raw.mkdir(parents=True, exist_ok=True)
        mock_raw_str = str(mock_raw)
        cfg_file = Path(tmp) / "cluster.test.json"
        cfg_file.write_text(
            json.dumps(
                {
                    "nodes": {"local": {"ip": "127.0.0.1", "user": USER_HOME.name, "home": str(USER_HOME), "disks": ["/tmp"]}},
                    "frozen_readonly_paths": [mock_raw_str],
                    "gpu_auto_reserve": {"service_name": "gpu-auto-reserve.service"},
                }
            ),
            encoding="utf-8",
        )
        mock_env = {"AUTO_RESEARCH_CLUSTER_CONFIG": str(cfg_file)}
        test_binaries_and_plugin()
        test_mcp_protocol_and_ultra_default(mock_env, mock_raw_str)
        test_cluster_and_proxy_clis(mock_env, mock_raw_str)
        test_hooks_and_project_lifecycle(mock_env, mock_raw_str)
        test_v2_scientist_two_and_live_v1_migration(mock_env)
    print("=== ALL CHECKS PASSED ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
