"""Exercise real stdio / process boundaries with an offline stand-in for Codex."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "mcp"), str(ROOT / "scripts")]
from ar_config import get_runtime_profile
import astra_runtime as rt
import codex_astra_mcp as m

FAKE = """#!/usr/bin/python3
import json,sys,time,pathlib
message=sys.stdin.read().strip().splitlines()[-1]
if message=="retry" and not pathlib.Path("retry").exists():
    pathlib.Path("retry").touch()
    print("routing discovery timed out",file=sys.stderr)
    sys.exit(1)
print(json.dumps({"type":"thread.started","thread_id":"t1"}),flush=True)
if message=="pending":time.sleep(15)
if message=="delayed":time.sleep(1.4)
print(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":"partial"}}))
if message=="fail":sys.exit(1)
if message=="empty":sys.exit(0)
pathlib.Path(sys.argv[sys.argv.index("-o")+1]).write_text("FINAL "+message)
print(json.dumps({"type":"turn.completed"}))
"""


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=get_runtime_profile().ensure_isolated_tmp())
        self.addCleanup(temp.cleanup)
        self.p = Path(temp.name)
        cli = self.p / "fake"
        cli.write_text(FAKE)
        cli.chmod(0o700)
        # Keep SQLite and native execution inside the fixture, even on a shared login node.
        conf = self.p / "cluster.json"
        conf.write_text(json.dumps({"isolation": {
            "enabled": True, "workspace_root": str(ROOT), "allowed_write_roots": [str(ROOT), str(self.p)],
            "codex_home": str(self.p / "codex"), "node_local_base": str(self.p / "node"),
            "stage_codex_binary_to_local_disk": False,
        }}))
        env = patch.dict(
            os.environ,
            CODEX_BIN=str(cli),
            AUTO_RESEARCH_CLUSTER_CONFIG=str(conf),
            AR_STATE_HOME=str(self.p / "state"),
            ASTRA_REASONING_EFFORT="ultra",
            AUTO_RESEARCH_HOME=str(ROOT),
        )
        env.start()
        self.addCleanup(env.stop)

    def rpc(self, name, **kw):
        payload = {
            "jsonrpc": "2.0",
            "method": "tools/call",
            "id": 1,
            "params": {"name": name, "arguments": kw},
        }
        with subprocess.Popen(
            [sys.executable, ROOT / "mcp/codex_astra_mcp.py"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        ) as p:
            p.stdin.write(json.dumps(payload) + "\n")
            p.stdin.flush()
            res = json.loads(p.stdout.readline())["result"]
            p.stdin.close()
            p.wait(timeout=10)
        return res["content"][0]["text"], res["isError"]

    def submit(self, text):
        msg, error = self.rpc("astra_consult", cwd=str(self.p), prompt=text, background=True)
        self.assertFalse(error, msg)
        return re.search(r"\d{8}_\d{6}_astra_consult_[0-9a-f]+", msg)[0]

    def test_real_detached_analysis_transport(self):
        import research_cycle as c
        from research_state import save, GOAL, LEDGER
        save(self.p/GOAL,dict(active=True,conversation_id="x",goal_version=1,
                               objective="study",codex_collaboration=True))
        (self.p/LEDGER).write_text((ROOT/"templates"/LEDGER).read_text())
        first=c.cycle(self.p,submit=True)
        self.assertIn("job_id",first)
        for _ in range(60):
            result=c.cycle(self.p)
            if result["status"]!="pending":
                break
            time.sleep(.1)
        self.assertEqual(result["status"],"ready",result)
        self.assertIn("study",result["analysis"])
        self.assertEqual(c.cycle(self.p,ack="adapt",reason="control",job_id=first["job_id"])["status"],"recorded")
        self.assertEqual(c.notify(self.p),"")

    def test_reload_progress_isolation(self):
        job = self.submit("delayed")
        path = rt.private_root() / "jobs" / job / "state.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        with patch.object(rt, "client_scope", return_value=("other", {})):
            self.assertTrue(m.handle_astra_wait({"job_id": job})[1])
            self.assertTrue(m.handle_astra_wait({"job_id": "latest"})[1])
        text, err = self.rpc("astra_wait", job_id=job, wait_sec=8)
        self.assertFalse(err, text)
        self.assertIn("FINAL delayed", text)
        self.assertEqual((text, err), self.rpc("astra_wait", job_id=job))
        self.assertIn(job, self.rpc("astra_wait", job_id="latest")[0])

    def test_nonzero_and_incomplete(self):
        for prompt in ("fail", "empty"):
            text, err = self.rpc("astra_consult", cwd=str(self.p), prompt=prompt)
            self.assertTrue(err, text)
            self.assertIn("diagnostic", text)

    def test_structure(self):
        schema = {"type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}}}
        self.assertTrue(rt.check_structure({"ok": True}, schema))
        self.assertFalse(rt.check_structure({"ok": 1}, schema))
        text, err = self.rpc("astra_consult", cwd=str(self.p), prompt="malformed", output_schema=schema)
        self.assertTrue(err, text)
        self.assertIn("Invalid structured result", text)

    def test_resume(self):
        text, err = self.rpc("astra_resume", cwd=str(self.p), thread_id="fake-id", prompt="resumed")
        self.assertFalse(err, text)
        self.assertIn("FINAL resumed", text)

    def test_cancel_by_worker(self):
        job = self.submit("pending")
        text, err = self.rpc("astra_wait", job_id=job, cancel=True)
        self.assertTrue(err, text)
        self.assertIn("CANCELED", text)

    def test_bounded_transport_retry(self):
        text, err = self.rpc("astra_consult", cwd=str(self.p), prompt="retry")
        if m.autonomous_tools():
            self.assertTrue(err, text)
            self.assertNotIn("**attempt**: " + chr(96) + "2", text)
            return
        self.assertFalse(err, text)
        self.assertIn("**attempt**: " + chr(96) + "2", text)

    def test_lost_identity_and_invalid_ids(self):
        rt.save(self.p / "state.json", dict(state="RUNNING", worker=dict(pid=os.getpid(), start="wrong")))
        self.assertEqual(rt.observed(self.p)["state"], "LOST")
        self.assertTrue(m.handle_astra_wait({"job_id": "../bad"})[1])
        self.assertTrue(m.handle_astra_wait({"cancel": True})[1])

    def test_linked_job_and_foreign_state(self):
        with patch.dict(os.environ, AR_STATE_HOME=str(ROOT.parent / "outside-test-workspace")):
            with self.assertRaises(ValueError):
                rt.private_root()
        job = "19700101_000000_astra_consult_1111111111111111"
        root = rt.jobs_dir()
        root.mkdir(parents=True)
        (root / job).symlink_to(self.p, target_is_directory=True)
        self.assertTrue(m.handle_astra_wait({"job_id": job, "cancel": True})[1])
        self.assertFalse((self.p / "cancel").exists())

    def test_worker_exits_between_observations(self):
        initial = dict(state="RUNNING", job_id="a", worker=dict(pid=123))
        final = dict(initial, state="SUCCEEDED")
        with patch.object(rt, "read", side_effect=[initial, final]), patch.object(rt, "identity", return_value=None):
            self.assertEqual(rt.observed(self.p), final)

    def test_timeout(self):
        tmp = self.p / "job"
        tmp.mkdir()
        job = m.start_codex_job(
            prof=m.get_runtime_profile(),
            tool_name="astra_consult",
            title="test",
            cmd=[os.environ["CODEX_BIN"]],
            prompt_stdin="pending",
            prompt_audit="",
            cwd=self.p,
            model="test",
            effort="ultra",
            sandbox_label="read-only",
            timeout_sec=1,
            tmpdir=tmp,
            last_msg_path=tmp / "out",
        )
        text, error = m.await_job_with_progress(job, 5)
        self.assertTrue(error)
        self.assertIn("TIMEOUT", text)
