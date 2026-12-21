"""Unit tests for Master Orchestrator Session Relay & Three-Tier Memory Handoff (v3.8)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "hooks"), str(ROOT / "scripts"), str(ROOT / "mcp")]

from ar_config import get_runtime_profile
import pre_tool_guard as guard
import research_state as state
import session_handoff as sh
import stop_goal_gate as gate


class SessionHandoffTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(dir=get_runtime_profile().ensure_isolated_tmp())
        self.addCleanup(td.cleanup)
        self.tmp = Path(td.name)
        self.proj = self.tmp / "demo_proj"
        subprocess.run(
            ["bash", str(ROOT / "scripts/init_experiment.sh"), str(self.proj), "Test generation relay"],
            check=True,
            capture_output=True,
            text=True,
        )
        self.app_dir = self.tmp / "agy_app"
        self.state_home = self.tmp / "ar_private"
        env = patch.dict(
            os.environ,
            {
                "AR_STATE_HOME": str(self.state_home),
                "ANTIGRAVITY_APP_DATA_DIR": str(self.app_dir),
                "AUTO_RESEARCH_HOME": str(ROOT),
                "AR_DISABLE_LS_RPC": "1",
            },
        )
        env.start()
        self.addCleanup(env.stop)

        self.goal_path = self.proj / state.GOAL
        g = state.read(self.goal_path)
        g.update(
            active=True,
            completed=False,
            codex_collaboration=False,
            conversation_id="gen-1-cid",
            session_generation=1,
        )
        state.save(self.goal_path, g)
        subprocess.run(
            ["git", "-C", str(self.proj), "commit", "-am", "bind gen-1"],
            check=True,
            capture_output=True,
        )

    def _log_trial(self, exp_id: str, decision: str, hypothesis: str, notes: str = "note"):
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts/log_experiment.py"),
                "--project-dir",
                str(self.proj),
                "--exp-id",
                exp_id,
                "--hypothesis",
                hypothesis,
                "--metric",
                "wer=8.1%",
                "--decision",
                decision,
                "--notes",
                notes,
            ],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", str(self.proj), "commit", "-am", f"log {exp_id}"],
            check=True,
            capture_output=True,
        )

    def _write_transcript(self, cid: str, lines: list[str], extra_full_bytes: int = 0):
        compact, full = sh.transcript_paths(cid)
        compact.parent.mkdir(parents=True, exist_ok=True)
        compact.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if extra_full_bytes > 0:
            with full.open("wb") as fh:
                fh.seek(extra_full_bytes - 1)
                fh.write(b"\n")

    def test_prepare_claim_lease_invariants_and_split_brain_guards(self):
        self._log_trial("exp00_base", "baseline", "Frozen anchor")
        self._log_trial("exp01_dead", "discard", "Unconstrained rank-128 drift", "severe overfitting")
        self._log_trial("exp02_win", "keep", "Orthogonal pullback control", "new SOTA")

        before_rev = state.version(state.read(self.goal_path))
        prep = sh.prepare_handoff(
            self.proj,
            memo="Finished P1 validation; ready for P2 counterfactual stage.",
            next_actions=["Check P2 data split", "Launch seed 42"],
            directives=["Always use Astra Ultra with small CPU verification experiments"],
            allow_dirty=False,
        )
        self.assertTrue(prep["ok"])
        self.assertEqual(prep["from_generation"], 1)
        self.assertEqual(prep["target_generation"], 2)
        self.assertLess(prep["packet_chars"], sh.MAX_PACKET_CHARS)

        # Goal scientific revision MUST remain 100% invariant across handoff metadata updates
        self.assertEqual(state.version(state.read(self.goal_path)), before_rev)

        # HANDOFF_CURRENT.md and bootstrap_prompt must be native Chinese by default
        pkt = (self.proj / sh.PACKET_FILENAME).read_text(encoding="utf-8")
        self.assertIn("主控会话交接胶囊", pkt)
        self.assertIn("默认交互语言", pkt)
        self.assertIn("必须默认使用自然、清晰的中文", prep["bootstrap_prompt"])
        self.assertFalse(prep["bootstrap_prompt"].startswith("/goal "))
        self.assertIn("Always use Astra Ultra", pkt)
        self.assertIn("DEAD-END / NEGATIVE-RESULT FIREWALL", pkt)
        self.assertIn("exp01_dead", pkt)
        self.assertIn("exp02_win", pkt)
        self.assertIn("Finished P1 validation", pkt)
        git_st = subprocess.check_output(
            ["git", "-C", str(self.proj), "status", "--porcelain"], text=True
        )
        # Only RESEARCH_GOAL.json changed (pending_handoff); HANDOFF_CURRENT.md & runs/ are excluded
        self.assertNotIn(sh.PACKET_FILENAME, git_st)

        # Before claim, Gen-1 still owns the lease and cannot claim its own outgoing ticket
        self.assertIsNotNone(gate.evaluate_goal(self.goal_path, "gen-1-cid"))
        with self.assertRaisesRegex(ValueError, "same retiring conversation_id"):
            sh.claim_handoff(self.proj, token=prep["token"], conversation_id="gen-1-cid")

        # Abort test + re-prepare
        aborted = sh.abort_handoff(self.proj)
        self.assertTrue(aborted["aborted"])
        self.assertIsNone(state.read(self.goal_path).get("pending_handoff"))

        prep2 = sh.prepare_handoff(self.proj, memo="Retry handoff")
        claimed = sh.claim_handoff(self.proj, token=prep2["token"], conversation_id="gen-2-cid")
        self.assertTrue(claimed["ok"])
        self.assertEqual(claimed["session_generation"], 2)
        self.assertEqual(state.version(state.read(self.goal_path)), before_rev)

        # Idempotent re-claim by Gen-2 succeeds cleanly
        self.assertTrue(
            sh.claim_handoff(self.proj, token=prep2["token"], conversation_id="gen-2-cid")["idempotent"]
        )

        # Split-Brain Guard 1: Stop hook immediately stops retired Gen-1, continues active Gen-2
        self.assertIsNone(gate.evaluate_goal(self.goal_path, "gen-1-cid"))
        self.assertIsNotNone(gate.evaluate_goal(self.goal_path, "gen-2-cid"))

        # Split-Brain Guard 2: PreToolUse hook blocks retired Gen-1 from editing or running mutating commands
        p_write_old = subprocess.run(
            [sys.executable, str(ROOT / "hooks/pre_tool_guard.py")],
            input=json.dumps(
                {
                    "conversationId": "gen-1-cid",
                    "cwd": str(self.proj),
                    "toolCall": {"name": "write_file", "args": {"Path": str(self.proj / "src/a.py")}},
                }
            ),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(json.loads(p_write_old.stdout)["decision"], "deny")

        p_cmd_old = subprocess.run(
            [sys.executable, str(ROOT / "hooks/pre_tool_guard.py")],
            input=json.dumps(
                {
                    "conversationId": "gen-1-cid",
                    "cwd": str(self.proj),
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "python3 train.py"}},
                }
            ),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(json.loads(p_cmd_old.stdout)["decision"], "deny")

        # Active Gen-2 is allowed cleanly
        p_write_new = subprocess.run(
            [sys.executable, str(ROOT / "hooks/pre_tool_guard.py")],
            input=json.dumps(
                {
                    "conversationId": "gen-2-cid",
                    "cwd": str(self.proj),
                    "toolCall": {"name": "write_file", "args": {"Path": str(self.proj / "src/a.py")}},
                }
            ),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(json.loads(p_write_new.stdout)["decision"], "allow")

    def test_context_health_zones_goal_gate_and_12h_cooldown(self):
        import time as _time

        # 1. Interactive session WITHOUT /goal: even at 160 MB & 15h old, auto-handoff MUST remain OFF
        old_start = round(_time.time() - 15 * 3600, 2)
        g = state.read(self.goal_path)
        g["generation_started_epoch"] = old_start
        state.save(self.goal_path, g)

        self._write_transcript(
            "gen-1-cid",
            ['{"step_index": 0, "type": "USER_INPUT", "content": "<USER_REQUEST>\\n普通交互提问"}'],
            extra_full_bytes=160 * 1024 * 1024,
        )
        h_no_goal = sh.check_context_health("gen-1-cid", state.read(self.goal_path))
        self.assertEqual(h_no_goal["zone"], "red")
        self.assertFalse(h_no_goal["goal_mode_active"])
        self.assertFalse(h_no_goal["auto_handoff_due"])
        # Stop gate must NOT nag or inject CONTEXT_RED when /goal is not active
        msg_interactive = gate.evaluate_goal(self.goal_path, "gen-1-cid") or ""
        self.assertIn("请默认使用中文汇报推进", msg_interactive)
        self.assertNotIn("CONTEXT_RED", msg_interactive)
        self.assertNotIn("CONTEXT_YELLOW", msg_interactive)
        with self.assertRaisesRegex(ValueError, "未开启 /goal"):
            sh.rotate_tmux_handoff(self.proj, tmux_session="ar-demo", manual=False)

        # 2. Session WITH /goal, but only 3h old and 3 MB / 450 steps (exact replica of premature 2h churn):
        #    MUST stay GREEN and block premature auto-handoff!
        recent_start = round(_time.time() - 3 * 3600, 2)
        g["generation_started_epoch"] = recent_start
        state.save(self.goal_path, g)
        steps_450 = [
            '{"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>\\n/goal 通宵推进实验"}'
        ] + [f'{{"step_index": {i}, "type": "GENERIC"}}' for i in range(1, 450)]
        self._write_transcript("gen-1-cid", steps_450, extra_full_bytes=3 * 1024 * 1024)
        h_young = sh.check_context_health("gen-1-cid", state.read(self.goal_path))
        self.assertTrue(h_young["goal_mode_active"])
        self.assertEqual(h_young["zone"], "green")
        self.assertFalse(h_young["cooldown_satisfied"])
        self.assertFalse(h_young["auto_handoff_due"])
        with self.assertRaisesRegex(ValueError, "尚未达到换代阈值或最低冷却间隔"):
            sh.rotate_tmux_handoff(self.proj, tmux_session="ar-demo", manual=False)

        # 3. Session WITH /goal AND >=12h cooldown AND >=140 MB red threshold -> auto_handoff_due = True!
        g["generation_started_epoch"] = old_start
        state.save(self.goal_path, g)
        self._write_transcript("gen-1-cid", steps_450, extra_full_bytes=150 * 1024 * 1024)
        h_due = sh.check_context_health("gen-1-cid", state.read(self.goal_path))
        self.assertTrue(h_due["goal_mode_active"])
        self.assertEqual(h_due["zone"], "red")
        self.assertTrue(h_due["cooldown_satisfied"])
        self.assertTrue(h_due["auto_handoff_due"])
        msg_due = gate.evaluate_goal(self.goal_path, "gen-1-cid") or ""
        self.assertIn("CONTEXT_RED", msg_due)
        self.assertIn("session_handoff.py rotate-tmux", msg_due)

    def test_auto_relay_and_takeover_and_tier3_transcript_search(self):
        import time as _time

        g = state.read(self.goal_path)
        g["generation_started_epoch"] = round(_time.time() - 14 * 3600, 2)
        state.save(self.goal_path, g)
        self._write_transcript(
            "gen-1-cid",
            [
                '{"step_index": 0, "type": "USER_INPUT", "content": "<USER_REQUEST>\\n/goal 持续自主探索"}',
                '{"step_index": 1, "note": "Discovered Jacobian pullback G_k collapse at k=18"}',
                '{"step_index": 2, "secret": "api_key=super_secret_value_123"}',
            ],
            extra_full_bytes=150 * 1024 * 1024,
        )
        calls = []

        def fake_rpc(method: str, payload: dict, timeout: float = 10.0):
            calls.append((method, payload))
            if method == "CreateConversation":
                return {"conversation": {"id": "gen-2-auto"}}
            return {"conversation": {"id": payload.get("conversationId")}}

        with patch.object(sh, "call_conversation_service", side_effect=fake_rpc):
            relayed = sh.auto_relay_handoff(self.proj, memo="跨天波次自动交接")
        self.assertTrue(relayed["ok"])
        self.assertEqual(relayed["new_conversation_id"], "gen-2-auto")
        self.assertEqual(state.read(self.goal_path)["conversation_id"], "gen-2-auto")
        self.assertEqual(state.read(self.goal_path)["session_generation"], 2)
        create_calls = [p for m, p in calls if m == "CreateConversation"]
        self.assertEqual(len(create_calls), 1)
        self.assertEqual(create_calls[0]["model"], "pro")
        self.assertIn("[第2代-当前主控]", create_calls[0]["title"])
        # Auto-relayed /goal run MUST inherit `/goal ` prefix and Chinese mandate in bootstrap prompt
        sent_prompt = create_calls[0]["prompt"][0]["text"]
        self.assertTrue(sent_prompt.startswith("/goal 【Auto Research 第 2 代主控会话接班指令】"))
        self.assertIn("必须默认使用自然、清晰的中文", sent_prompt)

        # Tier-3 search finds Gen-1 verbatim note and scrubs secrets
        found = sh.search_ancestor_history(self.proj, query="Jacobian pullback G_k")
        self.assertEqual(found["total_hits_returned"], 1)
        self.assertEqual(found["hits"][0]["generation"], 1)

        scrubbed = sh.search_ancestor_history(self.proj, query="super_secret_value_123")
        self.assertEqual(scrubbed["total_hits_returned"], 1)
        self.assertIn("[REDACTED]", scrubbed["hits"][0]["snippet"])
        self.assertNotIn("super_secret_value_123", scrubbed["hits"][0]["snippet"])

        # Direct takeover when Gen-2 exited abruptly
        tk = sh.takeover_handoff(self.proj, conversation_id="gen-3-manual", memo="Manual recovery")
        self.assertTrue(tk["ok"])
        self.assertEqual(state.read(self.goal_path)["conversation_id"], "gen-3-manual")
        self.assertEqual(state.read(self.goal_path)["session_generation"], 3)

    def test_rotate_tmux_schedules_handoff_and_lets_retiring_gen_stop(self):
        fake_ok = subprocess.CompletedProcess([], 0, "", "")
        with patch.object(sh.subprocess, "run", return_value=fake_ok), patch.object(
            sh.subprocess, "Popen"
        ) as popen:
            res = sh.rotate_tmux_handoff(
                self.proj,
                tmux_session="ar-demo",
                memo="用户手动要求立即交接",
                next_actions=["核查 GPU 0 任务"],
                delay_sec=2.0,
                manual=True,
            )
        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "rotate-tmux")
        self.assertEqual(res["tmux_session"], "ar-demo")
        popen.assert_called_once()
        g = state.read(self.goal_path)
        self.assertTrue(g["pending_handoff"]["rotation_scheduled"])
        # Stop hook MUST allow Gen-1 to stop cleanly while 2s tmux respawn countdown runs
        self.assertIsNone(gate.evaluate_goal(self.goal_path, "gen-1-cid"))

        # Isolated tmux socket is honored when configured
        prof = get_runtime_profile()
        if prof.tmux_socket_name:
            with patch.dict(os.environ, {"TMUX": ""}):
                self.assertIn(prof.tmux_socket_name, sh.tmux_base_cmd())


if __name__ == "__main__":
    unittest.main()
