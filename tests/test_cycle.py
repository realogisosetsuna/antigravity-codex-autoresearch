import os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_cycle as c
from research_state import save, version, GOAL, LEDGER
from log_experiment import HEADER_V2


class CycleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.p = p = Path(tmp.name)
        (p / LEDGER).write_text("\t".join(HEADER_V2) + "\n")
        self.g = dict(
            active=True,
            conversation_id="owner",
            objective="x",
            codex_collaboration=True,
        )
        save(p / GOAL, self.g)
        self.jobs = {}
        for mock in [
            patch.dict(os.environ, AR_STATE_HOME=str(p / ".state")),
            patch.object(c, "launch", side_effect=self.launch),
            patch.object(c, "job", side_effect=self.jobs.__getitem__),
        ]:
            mock.start()
            self.addCleanup(mock.stop)

    def launch(self, p, role, prompt, key, thread=None, prepared=None):
        id = str(len(self.jobs))
        self.jobs[id] = dict(
            project=str(p),
            goal_revision=version(self.g),
            research_role=role,
            batch_key=key,
            job_id=id,
            state="RUNNING",
            last_message="ok",
        )
        return id

    def test_coalesce_and_ack(self):
        p = self.p
        self.assertIn("pending", c.notify(p))
        with (p / LEDGER).open("a") as f:
            f.write("\n")
        self.assertTrue(c.cycle(p, submit=True)["newer_evidence"])
        self.assertEqual(len(self.jobs), 1)
        self.jobs["0"]["state"] = "SUCCEEDED"
        with self.assertRaises(ValueError):
            c.cycle(p, ack="accept", job_id="0", reason="stale")
        self.assertEqual(c.cycle(p, submit=True)["job_id"], "1")
        self.jobs["1"]["state"] = "SUCCEEDED"
        self.assertEqual(
            c.cycle(p, ack="adapt", job_id="1", reason="new control")["status"],
            "recorded",
        )
        self.assertEqual(c.notify(p), "")
        self.assertEqual(len(self.jobs), 2)

    def test_closed_and_provenance(self):
        p = self.p
        save(p / GOAL, dict(self.g, completed=True))
        self.assertEqual(c.notify(p), "")
        save(p / GOAL, self.g)
        c.notify(p)
        self.jobs["0"]["project"] = "wrong"
        with self.assertRaises(ValueError):
            c.cycle(p)

    def test_thread_budget(self):
        r = dict(thread_id="abc", state="SUCCEEDED")
        with patch.object(
            c.bridge.windows,
            "previous",
            return_value=dict(
                model=c.MODEL,
                history_tokens=2,
                research_role="analysis",
                sandbox_mode=(
                    "danger-full-access" if c.autonomous_tools() else "read-only"
                ),
            ),
        ), patch.object(
            c.bridge.windows,
            "decide",
            return_value=dict(expected_effective=100, estimated_tokens=60),
        ) as plan:
            self.assertEqual(c.reusable(self.p, r, dict(turn=3), "x"), "abc")
            self.assertEqual(c.reusable(self.p, r, dict(turn=12), "x"), "abc")
            self.assertIsNone(
                c.reusable(self.p, r, dict(turn=2, revision="wrong"), "x")
            )
            self.assertIsNone(
                c.reusable(
                    self.p, dict(r, context=dict(compactions=1)), dict(turn=2), "x"
                )
            )
            plan.return_value["estimated_tokens"] = 70
            self.assertIsNone(c.reusable(self.p, r, dict(turn=2), "x"))

    def test_event_owner_waits_for_worker(self):
        def complete(_):
            self.jobs["0"]["state"] = "SUCCEEDED"

        with patch.object(c.time, "sleep", side_effect=complete) as slept:
            c.handle_event(self.p)
            slept.assert_called_once()
        self.assertEqual(len(self.jobs), 1)
        self.assertEqual(c.cycle(self.p)["status"], "ready")

    def test_topic_and_dynamic_budget(self):
        first = c.focus(self.p, self.g)
        (self.p / c.LOCK).write_text("{}")
        self.assertNotEqual(first, c.focus(self.p, self.g))
        with patch.object(
            c.bridge.windows,
            "limits",
            return_value=dict(standard=272000, extended=872000, percent=95),
        ):
            for size, window in [(20, 272000), (600000, 872000)]:
                (self.p / "RESEARCH_PLAN.md").write_text(
                    ("a" * 99 + "\n") * (size // 100)
                )
                pack, args = c.prepare(self.p, self.g, "analysis")
                plan = c.bridge.windows.decide(args, c.MODEL, "x", self.p, str(self.p))
                self.assertEqual(plan["requested_window"], window)

    def test_quiet_period_and_cap(self):
        def write(t):
            with (self.p / LEDGER).open("a") as f:
                f.write("\t".join([str(t)] * len(HEADER_V2)) + "\n")
            os.utime(self.p / LEDGER, (t, t))

        with patch.object(c.time, "time") as clock, patch.object(
            c.subprocess, "Popen"
        ) as worker:
            worker.return_value.pid = os.getpid()
            for t in (1000, 1050, 1100, 1150):
                write(t)
                clock.return_value = t
                self.assertEqual(c.cycle(self.p, submit=True)["status"], "batching")
                self.assertFalse(self.jobs)
            worker.assert_called_once()
            clock.return_value = 1181
            self.assertEqual(c.cycle(self.p, submit=True)["status"], "pending")
            self.assertEqual(len(self.jobs), 1)
            self.assertFalse((c.state_dir(self.p) / "batch.json").exists())

    def test_observed_coverage(self):
        r = c.coverage(
            dict(
                reads=[
                    dict(tool="read_source", hits=0),
                    dict(tool="paired_statistics", hits=1),
                ]
            )
        )
        self.assertFalse(r["source_read"])
        self.assertEqual(r["paired_checks"], 1)

    def test_parallel_receipt_summary(self):
        reads = [dict(tool="read_source", hits=1)] * 155 + [
            dict(tool="paired_statistics", check=dict(delta=1), hits=1)
        ]
        receipt = dict(reads=reads)
        self.assertEqual(c.coverage(receipt)["successful_reads"], 156)
        report = c.evidence_report(receipt)
        self.assertEqual(report["read_count"], 156)
        self.assertTrue(report["sampled"])
        self.assertEqual(report["reads"][-1]["tool"], "paired_statistics")
