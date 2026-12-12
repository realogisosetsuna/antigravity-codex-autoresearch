import json, os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import migrate_v3 as m
import hypothesis_ctl as h
import research_state as s
from research_cycle import bridge


class MigrationTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.p = p = Path(d.name)
        env = patch.dict(os.environ, AR_STATE_HOME=str(p / "private"))
        env.start()
        self.addCleanup(env.stop)
        self.g = dict(
            active=True,
            completed=False,
            completed_at="old",
            objective="goal",
            conversation_id="owner",
        )
        s.save(p / m.GOAL, self.g)
        s.save(
            p / m.TREE,
            dict(
                schema_version="2.0",
                selected_best_id="a",
                evolved_pool=[dict(status="full_good")] * 48,
            ),
        )
        self.original = (
            "\t".join(m.HEADER_V1)
            + "\n"
            + "ts\ta\tsha\tactor\th\tcfg\tm\tg\tkeep\\tnote\n"
        )
        (p / m.LEDGER).write_text(self.original)

    def test_stale_and_restorable(self):
        p = self.p
        before = m.checksums(p)
        info = m.migrate(p, queue="planned")
        self.assertEqual(before, m.checksums(p))
        self.assertEqual(info["repaired_lines"], [2])
        with self.assertRaises(ValueError):
            m.migrate(p, info["token"], queue="changed")
        info = m.migrate(p, info["token"], queue="planned")
        self.assertEqual(h.control(p)["action"], "harvest")
        self.assertEqual(h.control(p)["winners"], [])
        self.assertNotIn("completed_at", s.read(p / m.GOAL))
        self.assertEqual(s.read(p / m.GOAL)["conversation_id"], "owner")
        self.assertEqual(m.migrate(p)["status"], "current")
        self.assertEqual(s.ledger_info(p)["valid_ids"], 1)
        backup = Path(info["backup"])
        with (p / m.LEDGER).open("a") as f:
            f.write("new")
        with self.assertRaises(ValueError):
            m.restore_files(p, backup, info, m.FILES)

    def test_mid_write_rollback(self):
        p = self.p
        info = m.migrate(p)

        def fail(path, text):
            if path == p / m.TREE:
                raise OSError("simulated failure")
            s.atomic(path, text)

        with patch.object(m, "atomic", side_effect=fail), self.assertRaises(OSError):
            m.migrate(p, info["token"])
        self.assertEqual(m.checksums(p), info["before"])

    def test_closed_project_and_mcp(self):
        p = self.p
        s.save(p / m.GOAL, dict(self.g, completed=True))
        m.migrate(p, m.migrate(p)["token"])
        self.assertTrue(s.snapshot(p)["candidate_ready"])
        with patch.object(bridge.runtime, "client_scope", return_value=(str(p), None)):
            response, err = bridge.handle_astra_cycle(dict(submit=True))
            self.assertFalse(err)
            self.assertEqual(json.loads(response)["scheduler"]["action"], "closed")
            response, err = bridge.handle_astra_resume(
                dict(cwd=str(p), prompt="x", thread_id="unknown")
            )
            self.assertTrue(err)
            self.assertIn("fresh", response)

    def test_ambiguous_cells_rejected(self):
        with self.assertRaises(ValueError):
            m.transform(self.original.replace("note", r"\tmore"))
