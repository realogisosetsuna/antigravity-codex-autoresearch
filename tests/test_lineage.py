import os, sys, tempfile, unittest, json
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
        ):
            log.main()

    def test_parent_validation(self):
        for parent in ("bad", "x"):
            with self.assertRaises(ValueError):
                self.add("x", parent)
        self.assertFalse(list((s.state_dir(self.p) / "attempts").glob("*.json")))
        self.add("p", "-")
        self.add("x", "p")
        self.assertEqual(s.ledger_info(self.p)["unknown_parents"], [])

    def test_repair(self):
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
