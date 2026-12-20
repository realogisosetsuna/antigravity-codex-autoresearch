"""Offline contract, evidence and interoperability tests."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / k) for k in ("hooks", "scripts")]
import research_state as state
import stop_goal_gate as gate
import integrity_audit as audit
from log_experiment import HEADER_V2


class ResearchStateTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.p = Path(td.name)
        env = patch.dict(os.environ, AR_STATE_HOME=str(self.p / "private"))
        env.start()
        self.addCleanup(env.stop)
        self.goal = self.p / state.GOAL
        self.cfg = dict(research_mode="enforce", active=True, completed=True,
                        min_experiments=1, goal_version=1, required_files=[state.LEDGER])
        state.save(self.goal, self.cfg)
        self.cmd = ["--exp-id", "e", "--git-sha", "123", "--hypothesis", "A", "--metric", "v=0.5", "--decision", "keep"]

    def cli(self, name, *args, rc=0):
        r = subprocess.run([sys.executable, ROOT/"scripts"/(name+".py"), "--project-dir", self.p, *args],
                           text=True, capture_output=True)
        self.assertEqual(r.returncode, rc, r.stdout+r.stderr)
        return r.stdout

    def test_obsolete_override_cannot_bypass_strict_gate(self):
        self.assertIsNotNone(gate.evaluate_goal(self.goal))
        self.cfg["research_mode"] = "shadow"
        state.save(self.goal, self.cfg)
        before = self.goal.read_bytes()
        self.assertIsNotNone(gate.evaluate_goal(self.goal))
        d = state.state_dir(self.p)
        self.assertFalse(state.read(d/"status.json")["candidate_ready"])
        self.assertEqual(self.goal.read_bytes(), before)
        self.assertEqual((d/"status.json").stat().st_mode & 0o777, 0o600)
        self.cli("project_doctor", "--record", "--decision", "hold", "--reason", "missing")
        self.cfg["goal_version"] += 1
        state.save(self.goal, self.cfg)
        self.assertEqual(json.loads(self.cli("project_doctor","--record"))["last_decision"], {})

    def test_bound_conversation(self):
        state.save(self.goal, dict(self.cfg, conversation_id="owner"))
        self.assertIsNone(gate.evaluate_goal(self.goal, "other"))
        self.assertIsNotNone(gate.evaluate_goal(self.goal, "owner"))

    def test_replayed_attempts_and_malformed_rows(self):
        ledger = self.p / state.LEDGER
        ledger.write_text("\t".join(HEADER_V2)+"\n")
        for run in ("1","1","2"):
            self.cli("log_experiment", *self.cmd, "--run-id", run)
        self.assertEqual(len(ledger.read_text().splitlines()), 2)
        self.assertEqual(len(list((state.state_dir(self.p)/"attempts").glob("*.json"))), 2)
        self.cli("log_experiment", *self.cmd, "--metric", "v=0.7", rc=1)
        with ledger.open("a") as f:
            f.write("x\ttoo_short\n")
        self.assertEqual(state.ledger_info(self.p)["malformed_lines"], [3])
        self.assertIsNotNone(gate.evaluate_goal(self.goal))

    def test_concurrent_registration(self):
        procs = [subprocess.Popen([sys.executable,ROOT/"scripts/log_experiment.py","--project-dir",self.p,*self.cmd],
                                  stdout=subprocess.DEVNULL) for _ in range(5)]
        self.assertEqual([p.wait(timeout=10) for p in procs], [0]*5)
        self.assertEqual(state.ledger_info(self.p)["rows"], 1)

    def test_signed_sources_and_goal(self):
        self.cli("log_experiment", *self.cmd)
        state.save(self.goal, dict(self.cfg,quality_gates={"require_integrity_audit":True}))
        src = self.p/"model.py"
        src.write_text("one\n")
        state.save(self.p/state.ALIGN,dict(aligned=True,mappings=[dict(file="model.py",start_line=1,end_line=1)]))
        state.save(self.p/state.AUDIT, dict(passed=True))
        self.assertIn("missing evidence", gate.evaluate_goal(self.goal))
        self.cli("integrity_audit")
        self.assertIsNone(gate.evaluate_goal(self.goal))
        src.write_text("two\n")
        self.assertIn("stale", gate.evaluate_goal(self.goal))
        src.write_text("one\n")
        state.save(self.goal,dict(state.read(self.goal),goal_version=3))
        self.assertIn("stale", gate.evaluate_goal(self.goal))

    def test_lock_and_alignment(self):
        path=self.p/state.LOCK
        state.save(path,dict(active=False,locked_files={},extension={"keep":True}))
        self.assertFalse(audit.audit_i2_spec(self.p,True)["passed"])
        r=subprocess.run([sys.executable,ROOT/"scripts/lock_eval_protocol.py","lock","--project-dir",self.p],
                         capture_output=True)
        self.assertEqual(r.returncode,0)
        self.assertTrue(state.read(path)["extension"]["keep"])
        state.save(self.p/state.ALIGN, dict(aligned=True,mappings=[]))
        self.assertFalse(audit.audit_i4_method_code(self.p,True)["passed"])

    def test_metric_and_coverage(self):
        self.cli("log_experiment", *self.cmd)
        state.save(self.goal, dict(self.cfg,quality_gates={"require_integrity_audit":True,"require_reproduction":True},
                                  reproduction_metrics=[dict(file="metric.json",key="acc",expected=0.9,atol=0.01)]))
        state.save(self.p/"metric.json",dict(acc=0.3))
        self.cli("integrity_audit","--repro-cmd","true",rc=2)
        state.save(self.p/"metric.json",dict(acc=0.902))
        self.cli("integrity_audit",rc=2)
        self.cli("integrity_audit","--repro-cmd","true")
        self.assertIsNone(gate.evaluate_goal(self.goal))

    def test_stop_gate_is_side_effect_free_on_active_collaboration(self):
        active_goal = dict(
            self.cfg,
            completed=False,
            conversation_id="owner",
            codex_collaboration=True,
        )
        state.save(self.goal, active_goal)
        self.cli("log_experiment", *self.cmd)
        collab_file = state.state_dir(self.p) / "collaboration.json"
        # Reset any collaboration file created by log_experiment's own notify()
        if collab_file.exists():
            collab_file.unlink()
        batch_file = state.state_dir(self.p) / "batch.json"
        if batch_file.exists():
            batch_file.unlink()
        msg = gate.evaluate_goal(self.goal, "owner")
        self.assertIn("Auto Research v3", msg)
        self.assertFalse(collab_file.exists())
        self.assertFalse(batch_file.exists())
