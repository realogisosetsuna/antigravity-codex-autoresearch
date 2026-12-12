"""Ledger watcher contracts. Never contact a server or run a model."""
import contextlib
import io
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
import watch_results as watch


class WatcherTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=watch.get_runtime_profile().ensure_isolated_tmp())
        self.addCleanup(tmp.cleanup)
        workspace = Path(tmp.name) / "workspace"
        self.p = workspace / "project"
        self.p.mkdir(parents=True)
        config = workspace / "cluster.json"
        config.write_text(json.dumps({"isolation": {"enabled": True, "workspace_root": str(workspace),
                                                    "tmux_socket_name": "test_ar"}}))
        env = patch.dict(os.environ, AUTO_RESEARCH_CLUSTER_CONFIG=str(config),
                         AR_STATE_HOME=str(workspace / "private"), GEMINI_API_KEY="dummy-only")
        env.start()
        self.addCleanup(env.stop)
        self.profile = watch.get_runtime_profile()
        self.goal = dict(active=True, completed=False, codex_collaboration=True, conversation_id="owner")
        watch.save(self.p / watch.GOAL, self.goal)
        self.ledger = self.p / watch.LEDGER
        self.ledger.write_text("header\nold\n")
        self.request = watch.watcher_path(self.p, "request.json")
        self.spec = dict(token="t1", interval=5, binding=watch.binding(self.p), baseline=watch.sample(self.p))

    def cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            watch.main(["--project-dir", str(self.p), *args])
        return json.loads(out.getvalue())

    def test_install_status_and_safe_stop(self):
        session = "ar_ledger_" + watch.digest(str(self.p))[:16]
        alive = False

        def client(cmd, **kw):
            nonlocal alive
            self.assertEqual(cmd[:3], ["tmux", "-L", "test_ar"])
            self.assertNotIn("GEMINI_API_KEY", kw["env"])
            self.assertNotIn("dummy-only", str(cmd))
            if "new-session" in cmd:
                self.assertIn(session, cmd)
                self.assertIn("-i", cmd)
                self.assertIn("--_watch", cmd)
                alive = True
                return subprocess.CompletedProcess(cmd, 0)
            self.assertEqual(cmd[-3:], ["has-session", "-t", "=" + session])
            return subprocess.CompletedProcess(cmd, 0 if alive else 1)

        with patch.object(watch.subprocess, "run", side_effect=client), patch.object(
            watch, "worker_running", side_effect=lambda p: alive and bool(watch.read(self.request, {}).get("token"))
        ):
            self.assertFalse(self.cli("--status")["running"])
            initial = self.cli("--install")
            self.assertTrue(initial["running"])
            self.assertEqual(self.cli("--status"), initial)
            before = self.request.read_bytes()
            self.assertEqual(self.cli("--install"), initial)
            self.assertEqual(self.request.read_bytes(), before)
            self.assertFalse(self.cli("--stop")["running"])
            self.assertFalse(self.cli("--stop")["running"])
            self.assertFalse(self.cli("--status")["running"])
            with self.assertRaisesRegex(ValueError, "occupied"):
                self.cli("--install")

    def test_stable_changes_only(self):
        watch.save(self.request, self.spec)
        ticks = 0
        events = []

        def sleep(_):
            nonlocal ticks
            ticks += 1
            if ticks > 65:
                self.fail("worker did not stop")
            if ticks == 5:
                self.ledger.touch()
            elif ticks == 10:
                self.ledger.write_text("partial")
            elif ticks == 15:
                self.ledger.write_text("updated")
            elif ticks == 35:
                self.ledger.write_text("updated")
            elif ticks == 45:
                self.ledger.write_text("new update")
            elif ticks == 60:
                watch.save(self.request, dict(self.spec, token=None))

        with patch.object(watch.time, "sleep", side_effect=sleep), patch.object(watch.subprocess, "Popen") as popen:
            popen.return_value.poll.side_effect = lambda: events.append(ticks) or 0
            popen.return_value.returncode = 0
            watch.run_watcher(self.p, self.profile, "t1")
            self.assertEqual(popen.call_count, 2)
            self.assertEqual(events, [25, 55])
            self.assertEqual(popen.call_args.args[0][-3:], ["--project-dir", str(self.p), "--event"])
            self.assertNotIn("GEMINI_API_KEY", popen.call_args.kwargs["env"])

    def test_lock_and_owner(self):
        with watch.locked(self.p, "worker.lock"):
            self.assertTrue(watch.worker_running(self.p))
            with self.assertRaises(BlockingIOError):
                watch.run_watcher(self.p, self.profile, "t1")
        self.assertFalse(watch.worker_running(self.p))
        watch.save(self.request, self.spec)
        watch.save(self.p / watch.GOAL, dict(self.goal, conversation_id="other"))
        with patch.object(watch.subprocess, "Popen") as call:
            watch.run_watcher(self.p, self.profile, "t1")
            call.assert_not_called()
        watch.save(self.p / watch.GOAL, dict(self.goal, completed=True))
        with patch.object(watch.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "active bound"):
                self.cli("--install")
            run.assert_not_called()

    def test_boundary_and_legacy_units(self):
        self.ledger.unlink()
        self.ledger.symlink_to(self.p.parent.parent / "outside")
        with self.assertRaisesRegex(ValueError, "outside isolated"):
            watch.sample(self.p)
        units = watch.units(self.p)
        self.assertTrue(any("PathChanged=" in text for text in units.values()))
        self.assertTrue(any("--event" in text for text in units.values()))
        with patch.object(watch.subprocess, "run") as run:
            self.profile.tmux_socket_name = "default"
            with self.assertRaisesRegex(ValueError, "private named"):
                watch.tmux(self.profile, "has-session")
            run.assert_not_called()
