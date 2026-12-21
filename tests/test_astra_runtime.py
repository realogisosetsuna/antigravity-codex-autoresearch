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
import json,os,sys,time,pathlib
prompt=sys.stdin.read()
message=prompt.strip().splitlines()[-1]
if "Independent experiment preflight." in prompt:
    root=pathlib.Path(__file__).parent
    assert pathlib.Path.cwd()==root==pathlib.Path(sys.argv[sys.argv.index("-C")+1])
    assert pathlib.Path(os.environ["CODEX_HOME"])==root/"codex"
    assert pathlib.Path(os.environ["CODEX_SQLITE_HOME"]).is_relative_to(root/"node")
    assert "--no-daemon" in sys.argv and 'approval_policy="never"' in sys.argv
    assert "objective-not-for-review" not in prompt
    assert "--output-schema" in sys.argv
    assert "full-suite reruns" in prompt
    assert 'model_reasoning_effort="ultra"' in sys.argv
    followup="final targeted recheck" in prompt
    result=dict(checked=["runner.py:7 KL path traced"],blockers=[],missing=[],notes=[])
    if followup:
        assert "biased gradient" in prompt and "optional hardening example" not in prompt
        assert "finite difference" in prompt
    else:
        result["notes"].append("optional hardening example")
    if "hold wave" in prompt:
        result["blockers"].append(dict(file_line="runner.py:7",actual_trigger="terminal SDE",
            evidence="conditional term detached",impact="biased gradient",minimal_fix_or_test="restore coupling"))
    print(json.dumps({"type":"thread.started","thread_id":"review-test"}))
    print(json.dumps({"type":"item.completed","item":{"type":"command_execution","exit_code":0}}))
    pathlib.Path(sys.argv[sys.argv.index("-o")+1]).write_text(json.dumps(result))
    print(json.dumps({"type":"turn.completed"}))
    sys.exit(0)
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
if message=="tamper_lock":
    pathlib.Path("locked_eval.py").write_text("tampered")
if message=="check_env":
    import os
    scratch = pathlib.Path(os.environ["ASTRA_SCRATCH_DIR"])
    assert scratch.is_dir()
    (scratch / "probe.txt").write_text("ok")
    message = f"CUDA={os.environ.get('CUDA_VISIBLE_DEVICES','UNSET')};SCRATCH=OK"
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

    def test_review_survives_restart_and_stops_after_one_recheck(self):
        args = dict(cwd=str(self.p), review_id="wave", focus_prompt="hold wave")
        result, error = self.rpc("astra_review", **args, background=True)
        self.assertFalse(error, result)
        job = re.search(r"\d{8}_\d{6}_astra_review_[0-9a-f]+", result)[0]
        first, error = self.rpc("astra_wait", job_id=job, wait_sec=8)
        self.assertFalse(error, first)
        self.assertIn("**BLOCKED**", first)
        self.assertNotIn("astra_resume", first)
        self.assertIn(job, self.rpc("astra_review", **args)[0])
        args.update(changes="fix replay, finite difference test still fails")
        second, error = self.rpc("astra_review", **args)
        self.assertFalse(error, second)
        self.assertIn("**BLOCKED**", second)
        self.assertIn("Stop review", second)
        self.assertIn("effort=`ultra`", second)
        self.assertIn("Review closed", self.rpc("astra_review", **args)[0])
        self.assertTrue(self.rpc("astra_resume", cwd=str(self.p), thread_id="review-test", prompt="again")[1])
        rows = [json.loads(f.read_text()) for f in (rt.private_root() / "jobs").glob("*/state.json")]
        self.assertEqual(len(rows), 2)
        self.assertIn(job, [r["previous_review"] for r in rows])

    def test_review_notes_do_not_block_and_other_launches_stay_independent(self):
        args = dict(cwd=str(self.p), review_id="wave-1")
        first, error = self.rpc("astra_review", **args)
        self.assertFalse(error, first)
        self.assertIn("**NO_BLOCKERS**", first)
        self.assertIn("optional hardening example", first)
        self.assertIn("Review closed", self.rpc("astra_review", **args, changes="more")[0])
        alignment, error = self.rpc("astra_review", **args, purpose="alignment")
        self.assertFalse(error, alignment)
        self.assertIn("FINAL Independently check equations", alignment)
        args.update(review_id="wave-2", focus_prompt="hold wave")
        self.assertTrue(self.rpc("astra_review", **args, changes="unknown prior")[1])
        self.assertIn("**BLOCKED**", self.rpc("astra_review", **args)[0])
        args.update(focus_prompt="resolved", changes="finite difference matches")
        self.assertIn("**NO_BLOCKERS**", self.rpc("astra_review", **args)[0])

    def test_preflight_uses_nested_goal_and_installation_policy(self):
        from research_state import GOAL, save, version

        path = self.p / "state" / "auto-research" / GOAL
        goal = dict(active=True, conversation_id="owner", objective="objective-not-for-review")
        args = dict(cwd=str(self.p), review_id="controls", reasoning_effort="medium")
        expected = "danger-full-access" if m.autonomous_tools() else "read-only"
        revisions = set()
        for revision in (1, 2):
            goal["goal_version"] = revision
            save(path, goal)
            revisions.add(version(goal))
            text, err = self.rpc("astra_review", **args)
            self.assertFalse(err, text)
            self.assertIn("**NO_BLOCKERS**", text)
            self.assertIn("Review closed", self.rpc("astra_review", **args)[0])
        rows = [json.loads(f.read_text()) for f in rt.jobs_dir().glob("*/state.json")]
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({r["review_scope"] for r in rows}), 2)
        self.assertEqual({r["goal_revision"] for r in rows}, revisions)
        self.assertEqual({r["sandbox_mode"] for r in rows}, {expected})
        self.assertFalse((self.p / GOAL).exists())

    def test_review_requires_evidence(self):
        report = dict(checked=["runner.py:10"], blockers=[], missing=[], notes=[])
        row = dict(state="SUCCEEDED", last_message=json.dumps(report))
        self.assertEqual(m.preflight.verdict(row), "INCOMPLETE")
        row.update(tool_results={"command_execution_ok": 1})
        for patch in ({"missing": ["check data overlap"]}, {"checked": [" "]},
                      {"blockers": [{"actual_trigger": ""}]}):
            row["last_message"] = json.dumps({**report, **patch})
            self.assertEqual(m.preflight.verdict(row), "INCOMPLETE")
        self.assertEqual(m.preflight.verdict(dict(state="FAILED")), "INCOMPLETE")

    def test_new_and_attached_clients_only_use_ultra_or_persistent(self):
        old = ("low", "medium", "high", "xhigh", "max")
        for requested in (*old, "ultra", "persistent"):
            expected = "persistent" if requested == "persistent" else "ultra"
            self.assertEqual(m.run_settings(dict(reasoning_effort=requested))[1], expected)
            state = dict(release="3.6.1", tool="astra_consult", reasoning_effort=requested, timeout_sec=900)
            cfg = dict(cmd=["-c", f'model_reasoning_effort="{requested}"'])
            rt.prepare_invocation(state, cfg)
            self.assertEqual(state["reasoning_effort"], expected)
            self.assertEqual(cfg["cmd"][-1], f'model_reasoning_effort="{expected}"')
            if requested in old:
                self.assertEqual(state["timeout_sec"], 1800)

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

    def test_gpu_shield_scratch_and_eval_lock_integrity_guard(self):
        text, err = self.rpc("astra_consult", cwd=str(self.p), prompt="check_env")
        self.assertFalse(err, text)
        self.assertIn("FINAL CUDA=;SCRATCH=OK", text)

        locked = self.p / "locked_eval.py"
        locked.write_text("clean\n")
        rt.save(
            self.p / "EVAL_PROTOCOL.lock.json",
            {"active": True, "locked_files": {"locked_eval.py": "sha"}},
        )
        text2, err2 = self.rpc("astra_consult", cwd=str(self.p), prompt="tamper_lock")
        self.assertTrue(err2, text2)
        self.assertIn("integrity_violation", text2)
        self.assertIn("Protected control/eval-lock file modified", text2)

    def test_hub_root_cwd_scoping_and_reconnect_latest(self):
        from research_state import GOAL, LEDGER

        sub = self.p / "projects" / "sub"
        other = self.p / "projects" / "other"
        sub.mkdir(parents=True)
        other.mkdir(parents=True)
        rt.save(sub / GOAL, {"active": True, "goal_version": 1, "objective": "sub"})
        rt.save(other / GOAL, {"active": True, "goal_version": 1, "objective": "other"})
        (sub / LEDGER).write_text((ROOT / "templates" / LEDGER).read_text())
        rt.save(sub / "HYPOTHESIS_TREE.json", json.loads((ROOT / "templates/HYPOTHESIS_TREE.json").read_text()))

        with patch.object(rt, "client_scope", return_value=(str(self.p), {"pid": 1})):
            cyc_txt, cyc_err = m.handle_astra_cycle({"cwd": str(sub)})
            self.assertFalse(cyc_err, cyc_txt)
            self.assertEqual(json.loads(cyc_txt)["release"], rt.VERSION)

        job = self.submit("delayed")
        # Simulate project job recorded under sub while reconnected client has a new PID at workspace root
        st_path = rt.private_root() / "jobs" / job / "state.json"
        st = json.loads(st_path.read_text())
        st["project"] = str(sub)
        st["owner"] = str(sub)
        rt.save(st_path, st)

        with patch.object(rt, "client_scope", return_value=(str(self.p), {"pid": 999999})):
            w_txt, w_err = m.handle_astra_wait({"job_id": "latest", "cwd": str(sub), "wait_sec": 8})
            self.assertFalse(w_err, w_txt)
            self.assertIn("FINAL delayed", w_txt)
            # Must not leak sub's job when querying sibling project `other`
            o_txt, o_err = m.handle_astra_wait({"job_id": "latest", "cwd": str(other)})
            self.assertTrue(o_err, o_txt)
