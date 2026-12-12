import os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_state as s
import log_experiment as log
from repair_lineage import repair


class Lineage(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.p = p = Path(temp.name)
        env = patch.dict(os.environ, AR_STATE_HOME=str(p / "priv"))
        env.start()
        self.addCleanup(env.stop)
        s.save(p / s.GOAL, dict(active=True))
        self.file = p / s.LEDGER
        self.cfg = "configs/config.yaml"
        s.atomic(p / self.cfg, "data")

    def add(self, name, parent):
        with patch.object(
            sys,
            "argv",
            [
                "log",
                "--project-dir",
                str(self.p),
                "--git-sha",
                "fixture",
                "--exp-id",
                name,
                "--parent-id",
                parent,
                "--hypothesis",
                "test",
                "--metric",
                "x=2",
                "--decision",
                "keep",
                "--config",
                self.cfg,
                "--evidence-file",
                self.cfg,
            ],
        ), patch("research_cycle.notify", return_value=""):
            log.main()

    def test_parent_validation(self):
        for parent in ("bad", "x"):
            with self.assertRaises(ValueError):
                self.add("x", parent)
        self.assertFalse(list((s.state_dir(self.p) / "attempts").glob("*.json")))
        self.add("p", "-")
        self.add("x", "p")
        self.assertEqual(s.ledger_info(self.p)["unknown_parents"], [])

    def break_parent(self):
        self.add("p_actual", "-")
        self.add("x", "p_actual")
        self.file.write_text(
            self.file.read_text().replace(
                "\tx\tfull\tp_actual\t", "\tx\tfull\tp_wrong\t"
            )
        )
        f = s.state_dir(self.p) / "attempts" / (s.digest(["x", "x"]) + ".json")
        rec = s.read(f)
        rec["experiment"]["parent_id"] = "p_wrong"
        s.save(f, rec)
        return f

    def test_repair(self):
        f = self.break_parent()
        plan = repair(self.p, "x", "p_actual")
        with self.assertRaises(ValueError):
            repair(self.p, "x", "p_actual", "bad")
        with patch("repair_lineage.save", side_effect=OSError):
            with self.assertRaises(OSError):
                repair(self.p, "x", "p_actual", plan["token"])
        self.assertEqual(s.fingerprint(f), plan["attempt"])
        self.file.write_text(self.file.read_text() + "\n")
        plan = repair(self.p, "x", "p_actual")
        repaired = repair(self.p, "x", "p_actual", plan["token"])
        self.assertTrue((Path(repaired["backup"]) / s.LEDGER).exists())
        self.assertEqual(s.read(f)["experiment"]["parent_id"], "p_actual")
        self.assertFalse(s.ledger_info(self.p)["unknown_parents"])

    def nested_controls(self):
        controls = self.p / "state" / "auto-research"
        controls.mkdir(parents=True)
        (self.p / s.GOAL).rename(controls / s.GOAL)
        s.save(controls / s.GOAL, dict(active=True, approved_queue="collect"))
        s.save(controls / "HYPOTHESIS_TREE.json", {
            "schema_version": "3.0",
            "epochs": {"1": {"trials": {"trial-1": {}}}},
        })
        return controls

    def test_nested_goal_and_hypothesis_are_preserved(self):
        controls = self.nested_controls()
        original = {f: f.read_bytes() for f in controls.iterdir()}
        f = self.break_parent()
        before = self.file.read_bytes().replace(b"\n", b"\r\n")
        self.file.write_bytes(before)
        plan = repair(self.p, "x", "p_actual")
        result = repair(self.p, "x", "p_actual", plan["token"])
        self.assertEqual((Path(result["backup"]) / s.LEDGER).read_bytes(), before)
        self.assertEqual(self.file.read_bytes(), before.replace(b"\tp_wrong\t", b"\tp_actual\t"))
        self.assertEqual(s.read(f)["experiment"]["parent_id"], "p_actual")
        self.add("from-tree", "trial-1")
        self.assertEqual(s.ledger_info(self.p)["unknown_parents"], [])
        self.assertEqual(original, {f: f.read_bytes() for f in controls.iterdir()})
        for name in (s.GOAL, "HYPOTHESIS_TREE.json"):
            self.assertFalse((self.p / name).exists())

    def test_imported_rows_without_receipts_are_never_inferred(self):
        self.nested_controls()
        f = self.break_parent()
        f.unlink()
        before = self.file.read_text().replace("\tx\tfull\t", "\tx\thistorical\t")
        self.file.write_text(before)
        with self.assertRaisesRegex(ValueError, "execution record"):
            repair(self.p, "x", "p_actual")
        self.assertEqual(self.file.read_text(), before)
        self.assertFalse(f.exists())

    def test_rollback_after_receipt_and_ledger_writes(self):
        f = self.break_parent()
        plan = repair(self.p, "x", "p_actual")

        def fail_summary(path, data):
            if path.name == "applied.json":
                raise OSError("simulated failure")
            s.save(path, data)

        with patch("repair_lineage.save", side_effect=fail_summary), self.assertRaises(OSError):
            repair(self.p, "x", "p_actual", plan["token"])
        self.assertEqual(s.fingerprint(f), plan["attempt"])
        self.assertEqual(s.fingerprint(self.file), plan["ledger"])

    def test_linked_receipts_and_backups_are_rejected(self):
        f = self.break_parent()
        plan = repair(self.p, "x", "p_actual")
        moved = self.p / "moved.json"
        f.rename(moved)
        f.symlink_to(moved)
        with self.assertRaises(ValueError):
            repair(self.p, "x", "p_actual", plan["token"])
        f.unlink()
        moved.rename(f)
        (s.state_dir(self.p) / "lineage").symlink_to(self.p, target_is_directory=True)
        with self.assertRaises(ValueError):
            repair(self.p, "x", "p_actual", plan["token"])
        self.assertFalse((self.p / plan["token"]).exists())
        self.assertEqual(s.fingerprint(self.file), plan["ledger"])
