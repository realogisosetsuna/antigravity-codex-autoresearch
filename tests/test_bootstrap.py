"""Offline project imports with a missing goal, including rollback and replay."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import migrate_v3 as m


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name).resolve()
        self.p = p = root / "experiment"
        p.mkdir()
        env = patch.dict(os.environ, AR_STATE_HOME=str(root / "private"))
        env.start()
        self.addCleanup(env.stop)
        self.source = root / "initial.json"
        self.goal = dict(
            active=True,
            conversation_id="synthetic-owner",
            objective="Compare matched controls",
            constraints={"repeat": 2},
            approved_queue={"round": "A", "tasks": 3},
            evidence_files=["reports/conclusion.md"],
        )
        m.save(self.source, self.goal)
        self.header = "\t".join(m.HEADER_V1)
        self.row = "t\te1\tsha\tactor\thypothesis\tcfg\tscore\tguard\tkeep\t[parent=x]"
        self.original = (self.header + "\n" + self.row + "\n").encode()
        (p / m.LEDGER).write_bytes(self.original)

    def migrate(self, token=None):
        return m.migrate(self.p, token, bootstrap_goal=self.source)

    def test_cli_preview_apply_and_restore_absent_controls(self):
        cmd = [
            sys.executable, str(ROOT / "scripts/migrate_v3.py"), "--project-dir",
            str(self.p), "--bootstrap-goal", str(self.source), "--phase", "collect",
        ]
        before = m.checksums(self.p)
        plan = json.loads(subprocess.check_output(cmd))
        self.assertEqual(before, m.checksums(self.p))
        self.assertIsNone(plan["before"][m.GOAL])
        self.assertIsNone(plan["before"][m.TREE])
        self.assertNotIn(self.goal["conversation_id"], json.dumps(plan))
        result = json.loads(subprocess.check_output(cmd + ["--apply", plan["token"]]))
        self.assertTrue(result["restored_copy_verified"])
        self.assertEqual(result["after"], m.checksums(self.p))
        g = m.read(self.p / m.GOAL)
        for key, value in self.goal.items():
            self.assertEqual(g[key], value)
        self.assertEqual(g["current_phase"], "collect")
        self.assertEqual(g["goal_version"], 1)
        self.assertEqual(g["project"], self.p.name)
        self.assertEqual(m.read(self.p / m.TREE)["epochs"], {})
        header, line = (self.p / m.LEDGER).read_text().splitlines()
        self.assertEqual(header.split("\t"), m.HEADER_V2)
        row = dict(zip(m.HEADER_V2, line.split("\t"), strict=True))
        self.assertEqual([row[k] for k in m.HEADER_V1], self.row.split("\t"))
        self.assertEqual([row[k] for k in m.HEADER_V2[2:5]], ["historical", "-", "0"])
        self.assertEqual(m.migrate(self.p)["status"], "current")
        with self.assertRaisesRegex(ValueError, "existing goal"):
            self.migrate()
        backup = Path(result["backup"])
        m.restore_files(self.p, backup, m.read(backup / "manifest.json"), m.FILES)
        self.assertEqual(m.checksums(self.p), before)
        self.assertEqual((self.p / m.LEDGER).read_bytes(), self.original)

    def test_nested_layout_is_bound_to_preview_and_restore(self):
        flat = self.migrate()
        state = self.p / "state" / "auto-research"
        state.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "stale preview"):
            self.migrate(flat["token"])
        plan = self.migrate()
        self.assertEqual(plan["locations"][m.LEDGER], m.LEDGER)
        result = self.migrate(plan["token"])
        backup = Path(result["backup"])
        for name in (m.GOAL, m.TREE):
            self.assertEqual(self.p / plan["locations"][name], state / name)
            self.assertTrue((state / name).is_file())
            self.assertFalse((self.p / name).exists())
        self.assertEqual(m.migrate(self.p)["status"], "current")
        self.assertEqual((backup / m.LEDGER).read_bytes(), self.original)
        m.restore_files(self.p, backup, result, m.FILES)
        self.assertFalse(list(state.iterdir()))
        self.assertEqual(m.checksums(self.p), flat["before"])

    def test_old_nested_tree_is_backed_up_and_recovered(self):
        state = self.p / "state" / "auto-research"
        state.mkdir(parents=True)
        old = {"schema_version": "2.0", "selected_best_id": "e1"}
        m.save(state / m.TREE, old)
        before = m.checksums(self.p)
        result = self.migrate(self.migrate()["token"])
        backup = Path(result["backup"])
        self.assertEqual(m.read(backup / m.TREE), old)
        self.assertEqual(m.read(state / m.TREE)["history"], [old])
        m.restore_files(self.p, backup, result, m.FILES)
        self.assertEqual(m.checksums(self.p), before)
        self.assertFalse((state / m.GOAL).exists())
        self.assertEqual(m.read(state / m.TREE), old)

    def test_reject_conflicting_or_redirected_layout(self):
        state = self.p / "state" / "auto-research"
        state.mkdir(parents=True)
        m.save(self.p / m.TREE, {"schema_version": "2.0"})
        with self.assertRaises(ValueError):
            self.migrate()
        (self.p / m.TREE).unlink()
        state.rmdir()
        state.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.migrate()

    def test_failure_after_final_replace_restores_exact_inputs(self):
        state = self.p / "state" / "auto-research"
        state.mkdir(parents=True)
        plan = self.migrate()
        atomic = m.atomic

        def fail_after_replace(path, body):
            atomic(path, body)
            if path == state / m.GOAL:
                raise OSError("directory sync failed")

        with patch.object(m, "atomic", fail_after_replace), self.assertRaises(OSError):
            self.migrate(plan["token"])
        self.assertEqual(m.checksums(self.p), plan["before"])

    def test_stale_bootstrap_and_unbound_active_goal(self):
        with self.assertRaisesRegex(ValueError, "bootstrap-goal"):
            m.migrate(self.p)
        plan = self.migrate()
        m.save(self.source, dict(self.goal, conversation_id="replacement"))
        with self.assertRaisesRegex(ValueError, "stale preview"):
            self.migrate(plan["token"])
        m.save(self.source, dict(self.goal, conversation_id=""))
        with self.assertRaisesRegex(ValueError, "conversation_id"):
            self.migrate()
        self.assertEqual(m.checksums(self.p), plan["before"])

    def test_wrong_project_and_unsafe_inputs(self):
        m.save(self.source, dict(self.goal, project="other"))
        with self.assertRaisesRegex(ValueError, "project mismatch"):
            self.migrate()
        m.save(self.source, dict(self.goal, evidence_files=["../initial.json"]))
        with self.assertRaisesRegex(ValueError, "project-relative"):
            self.migrate()
        link = self.root / "link"
        link.symlink_to(self.source)
        with self.assertRaisesRegex(ValueError, "regular bootstrap"):
            m.migrate(self.p, bootstrap_goal=link)
        (self.p / m.GOAL).symlink_to(self.root / "missing")
        with self.assertRaises(ValueError):
            self.migrate()

    def test_current_schema_still_validates_ledger_and_preserves_history(self):
        self.migrate(self.migrate()["token"])
        ledger = self.p / m.LEDGER
        valid = ledger.read_text()
        for broken in (
            "", valid.rstrip() + "\textra\n",
            valid.replace("historical", "unknown"),
            valid.replace("\t0\t", "\t-1\t"),
            valid + valid.splitlines()[1] + "\n",
        ):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                ledger.write_text(broken)
                m.migrate(self.p)
        ledger.write_bytes(self.original)
        self.assertEqual(m.migrate(self.p)["rows"], 1)
        tree = m.read(self.p / m.TREE)
        tree["epochs"]["1"] = {"trials": {}}
        m.save(self.p / m.TREE, tree)
        with self.assertRaisesRegex(ValueError, "active decision history"):
            m.migrate(self.p)



    def test_bound_hub_client_and_pending_import(self):
        import research_state as state
        import research_cycle as cycle
        import hypothesis_ctl as scheduler
        from astra_runtime import client_project
        sys.path.insert(0, str(ROOT / "hooks"))
        import stop_goal_gate as gate
        p = self.p
        (p / "state" / "auto-research").mkdir(parents=True)
        self.migrate(self.migrate()["token"])
        g = m.read(m.control_path(p, m.GOAL))
        cid = g["conversation_id"]
        with self.assertRaises(ValueError):
            state.bind_project(p, "wrong")
        state.bind_project(p, cid)
        self.assertIsNone(state.bound_project("other"))
        self.assertEqual(state.bound_project(cid), p)
        path = gate.find_goal_file(ROOT, [str(ROOT)], cid, self.root)
        self.assertEqual(path, p / "state" / "auto-research" / m.GOAL)
        with patch.object(Path, "read_bytes", return_value=b"agy\0--conversation\0synthetic-owner\0"):
            self.assertEqual(client_project(1, ROOT), p)
        with patch.object(cycle, "launch") as dispatch:
            self.assertIn("harvest", gate.evaluate_goal(path, cid))
            self.assertEqual(cycle.cycle(p, submit=True)["status"], "awaiting_evidence")
            self.assertIsNone(gate.evaluate_goal(path, "another"))
            dispatch.assert_not_called()
        self.assertEqual(scheduler.control(p)["action"], "harvest")
        state.save(path, dict(g, active=False))
        self.assertIsNone(state.bound_project(cid))

    def test_required_queue_receipts(self):
        import hypothesis_ctl as h
        g = dict(queue_completion={"receipts": [
            {"file": "state/done", "equals": {"total": 3}},
            {"file": "reports/result.json", "equals": {"status": "complete"}},
        ]})
        with self.assertRaises(ValueError):
            h.verify_queue(self.p, g)
        m.save(self.p / "state/done", {"total": 3})
        m.save(self.p / "reports/result.json", {"status": "preview"})
        with self.assertRaises(ValueError):
            h.verify_queue(self.p, g)
        m.save(self.p / "reports/result.json", {"status": "complete"})
        h.verify_queue(self.p, g)
        g["queue_completion"]["experiment_id"] = "missing"
        with self.assertRaises(ValueError):
            h.verify_queue(self.p, g)


if __name__ == "__main__":
    unittest.main()
