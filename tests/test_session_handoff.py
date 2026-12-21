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

import pre_tool_guard as guard
import research_state as state
import session_handoff as sh
import stop_goal_gate as gate


class SessionHandoffTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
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

        # HANDOFF_CURRENT.md must exist, contain key sections, and keep git worktree clean
        pkt = (self.proj / sh.PACKET_FILENAME).read_text(encoding="utf-8")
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

    def test_context_health_zones_and_stop_gate_advisories(self):
        self._write_transcript("gen-1-cid", ['{"step": 1}'], extra_full_bytes=10 * 1024 * 1024)
        self.assertEqual(sh.check_context_health("gen-1-cid")["zone"], "green")

        self._write_transcript("gen-1-cid", ['{"step": 1}'], extra_full_bytes=75 * 1024 * 1024)
        self.assertEqual(sh.check_context_health("gen-1-cid")["zone"], "yellow")
        self.assertIn("CONTEXT_YELLOW", gate.evaluate_goal(self.goal_path, "gen-1-cid") or "")

        self._write_transcript("gen-1-cid", ['{"step": 1}'], extra_full_bytes=120 * 1024 * 1024)
        self.assertEqual(sh.check_context_health("gen-1-cid")["zone"], "red")
        msg_semi = gate.evaluate_goal(self.goal_path, "gen-1-cid") or ""
        self.assertIn("CONTEXT_RED", msg_semi)
        self.assertIn("session_handoff.py rotate-tmux", msg_semi)

        g = state.read(self.goal_path)
        g["auto_handoff_mb"] = 100
        state.save(self.goal_path, g)
        msg_auto = gate.evaluate_goal(self.goal_path, "gen-1-cid") or ""
        self.assertIn("session_handoff.py auto-relay", msg_auto)

    def test_auto_relay_and_takeover_and_tier3_transcript_search(self):
        self._write_transcript(
            "gen-1-cid",
            [
                '{"step": 1, "note": "Discovered Jacobian pullback G_k collapse at k=18"}',
                '{"step": 2, "secret": "api_key=super_secret_value_123"}',
            ],
        )
        calls = []

        def fake_rpc(method: str, payload: dict, timeout: float = 10.0):
            calls.append((method, payload))
            if method == "CreateConversation":
                return {"conversation": {"id": "gen-2-auto"}}
            return {"conversation": {"id": payload.get("conversationId")}}

        with patch.object(sh, "call_conversation_service", side_effect=fake_rpc):
            relayed = sh.auto_relay_handoff(self.proj, memo="Overnight wave boundary")
        self.assertTrue(relayed["ok"])
        self.assertEqual(relayed["new_conversation_id"], "gen-2-auto")
        self.assertEqual(state.read(self.goal_path)["conversation_id"], "gen-2-auto")
        self.assertEqual(state.read(self.goal_path)["session_generation"], 2)
        create_calls = [p for m, p in calls if m == "CreateConversation"]
        self.assertEqual(len(create_calls), 1)
        self.assertEqual(create_calls[0]["model"], "pro")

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
                memo="Ready to hand off inside tmux",
                next_actions=["Verify GPU 0 job"],
                delay_sec=2.0,
            )
        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "rotate-tmux")
        self.assertEqual(res["tmux_session"], "ar-demo")
        popen.assert_called_once()
        g = state.read(self.goal_path)
        self.assertTrue(g["pending_handoff"]["rotation_scheduled"])
        # Stop hook MUST allow Gen-1 to stop cleanly while 2s tmux respawn countdown runs
        self.assertIsNone(gate.evaluate_goal(self.goal_path, "gen-1-cid"))


if __name__ == "__main__":
    unittest.main()
