"""CPU-only tests. Never use the host's cluster configuration or GPU control."""

import base64, json, os, socket, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from ar_config import get_runtime_profile
import job_runtime as jr
import cluster_ctl as ctl


class JobTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=get_runtime_profile().ensure_isolated_tmp())
        self.addCleanup(tmp.cleanup)
        self.p = Path(tmp.name)
        self.state = self.p / "status.json"
        self.control = self.p / "control"
        self.control.write_text(
            """#!/bin/sh
test "$*" = "prepare-use --consumer auto_research --gpus 3 --json" || exit 1
echo '{"ok":true,"consumer":"auto_research","prepared_gpus":[3],"allocated":[3]}'
"""
        )
        self.control.chmod(0o700)
        self.data = {
            "broker": {
                "allocations": {"auto_research": [3]},
                "target_quotas": {"auto_research": 1},
                "yield_requests": {},
            },
            "gpus": {"3": {"compute_pids": [], "owner": "auto_research"}},
        }
        self.store()
        self.cfg = dict(
            action="launch-bg",
            gpus="3",
            cmd="echo ok",
            project="first",
            workdir=str(self.p),
            log="new.log",
            pid_file="new.pid",
            min_free_gb=0,
            broker=True,
            control=str(self.control),
            status=str(self.state),
            reserved=[],
            node="sim",
            expect=[],
        )

    def store(self):
        self.state.write_text(json.dumps(self.data))

    def execute(self, **attrs):
        spec = dict(self.cfg, **attrs)
        src = (ROOT / "scripts/job_runtime.py").read_text() + "\nraise SystemExit(run(" + repr(spec) + "))"
        return subprocess.run(
            [sys.executable, "-c", src],
            cwd=self.p,
            env=dict(os.environ, HOME=str(self.p)),
            capture_output=True,
            text=True,
            timeout=6,
        )

    def submit(self, **attrs):
        res = self.execute(**attrs)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return json.loads(res.stdout)

    def check(self, row):
        res = self.execute(action="check-job", pid=row["pid"], job_id=row["job_id"], log="")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return json.loads(res.stdout.splitlines()[1])

    def finish(self, row):
        for _ in range(60):
            final = self.check(row)
            if final["state"] != "RUNNING":
                return final
            time.sleep(0.06)
        self.fail("Supervisor still running")

    def test_bad_preflight(self):
        for invalid in ("", "3,", "3,3", "-1", "3x", " 3", "4"):
            self.assertNotEqual(self.execute(gpus=invalid).returncode, 0)
        self.assertNotEqual(self.execute(reserved=[3]).returncode, 0)
        self.assertNotEqual(self.execute(status="missing").returncode, 0)
        self.assertNotEqual(self.execute(min_free_gb=10**10).returncode, 0)
        self.assertNotEqual(self.execute(control="/bin/true").returncode, 0)
        self.assertNotEqual(self.execute(control="/bin/false").returncode, 0)
        self.data["broker"]["target_quotas"]["auto_research"] = 0
        self.store()
        self.assertNotEqual(self.execute().returncode, 0)
        self.data["broker"]["target_quotas"]["auto_research"] = 1
        self.data["broker"]["yield_requests"]["3"] = {"to": "another"}
        self.store()
        self.assertNotEqual(self.execute().returncode, 0)
        self.assertFalse((self.p / "new.pid").exists())

    def test_legacy_shared_workdir(self):
        script = self.p / "topic-a" / "child.py"
        script.parent.mkdir()
        script.write_text("import time; time.sleep(1)")
        with subprocess.Popen([sys.executable, script], cwd=self.p) as child:
            self.assertTrue(jr.legacy_member(child.pid, self.p, "/hub/topic-a"))
            self.assertFalse(jr.legacy_member(child.pid, self.p, "/hub/topic-b"))
            self.assertFalse(jr.legacy_member(child.pid, self.p, None))
            self.assertFalse(jr.legacy_member(child.pid, self.p, "/hub/topic-a", isolated=True))
            self.assertTrue(jr.legacy_member(child.pid, self.p, str(script.parent), isolated=True))

    def test_concurrent(self):
        one = self.submit(cmd='sleep 1.4; echo "$CUDA_VISIBLE_DEVICES" > done', expect=["done"])
        self.assertNotEqual(self.execute(project="other", pid_file="2.pid").returncode, 0)
        two = self.submit(pid_file="2.pid", cmd="exit 3")
        self.assertEqual(self.finish(two)["exit_code"], 3)
        self.assertEqual(self.finish(one)["state"], "SUCCEEDED")
        self.assertEqual((self.p / "done").read_text().strip(), "3")
        self.assertEqual((self.p / "new.log").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.finish(self.submit(project="other"))["state"], "SUCCEEDED")

    def test_receipt_finalization_race(self):
        row = dict(job_id="a", state="RUNNING", supervisor=[100, "start", "boot"],
                   process=[101, "child", "boot"], heartbeat=time.time(), log="")
        path = self.p / "101.json"
        path.write_text(json.dumps(row))
        cfg = dict(pid=101, job_id="a")
        with patch.object(jr, "identity", side_effect=[None, row["supervisor"]]), patch("builtins.print") as out:
            jr.inspect_job(self.p, cfg)
            pending = json.loads(out.call_args.args[0])
            self.assertEqual(pending["state"], "RUNNING")
            self.assertTrue(pending["finalizing"])

        def finish(pid):
            if pid == 100:
                jr.atomic(path, json.dumps(dict(row, state="SUCCEEDED", exit_code=0)))
            return None

        with patch.object(jr, "identity", side_effect=finish), patch("builtins.print") as out:
            jr.inspect_job(self.p, cfg)
            self.assertEqual(json.loads(out.call_args.args[0])["state"], "SUCCEEDED")

    def test_artifacts_and_lost(self):
        (self.p / "old").write_text("stale")
        final = self.finish(self.submit(expect=["old", "missing"]))
        self.assertEqual(final["state"], "UNCONFIRMED")
        root = self.p / ".local/state/auto-research/cluster" / socket.gethostname()
        path = root / f"{final['pid']}.json"
        final["state"] = "RUNNING"
        final["supervisor"] = [os.getpid(), "old", "stale"]
        path.write_text(json.dumps(final))
        self.assertEqual(self.check(final)["state"], "LOST")
        self.assertNotEqual(self.execute(action="check-job", pid=final["pid"], job_id="wrong").returncode, 0)
        self.assertIn("RUNNING", self.execute(action="check-job", pid=os.getpid(), log="").stdout)
        self.assertNotEqual(self.execute(action="check-job", pid=-2, log="").returncode, 0)

    def test_exec_and_ssh(self):
        res = self.execute(action="exec", cmd='echo "$CUDA_DEVICE_ORDER"')
        self.assertEqual(res.stdout.strip(), "PCI_BUS_ID")
        fail = subprocess.CompletedProcess([], 255, "", "connection reset")
        with patch.object(ctl, "NODES", {"sim": {"user": "owner", "ip": "127.0.0.7"}}), patch.object(
            ctl, "local_node_name", return_value="local"
        ), patch.object(ctl.subprocess, "run", return_value=fail) as run:
            self.assertEqual(ctl.run_on_node("sim", "echo once").returncode, 255)
            self.assertEqual(run.call_count, 1)

    def test_isolated_worker_paths(self):
        workspace = self.p / "workspace"
        project = workspace / "topic"
        project.mkdir(parents=True)
        private = workspace / "private"
        frozen = workspace / "frozen"
        spec = dict(workspace=str(workspace), workdir=str(project), state_home=str(private),
                    private=[str(private)], protected=[str(frozen)], broker=False)
        escape = project / "outside"
        escape.symlink_to(self.p, target_is_directory=True)
        for invalid in (
            dict(log="outside/escape/log"), dict(pid_file="../../escape/pid"),
            dict(workdir=str(self.p)), dict(state_home=str(self.p / "escape")),
            dict(expect=["../frozen/metric"]), dict(log="../private/injected"),
            dict(action="check-job", log=str(self.control), pid=os.getpid(), tail=1),
        ):
            result = self.execute(**{**spec, **invalid})
            self.assertNotEqual(result.returncode, 0, invalid)
        self.assertFalse((self.p / "escape").exists())
        self.assertFalse((private / "injected").exists())
        self.assertFalse((project / "new.pid").exists())
        proc = self.execute(action="exec", **spec)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertTrue(list((private / "cluster" / socket.gethostname()).glob("*.json")))
        self.assertFalse((self.p / ".local").exists())

    def test_scheduler_gpu_mapping(self):
        with patch.dict(os.environ, SLURM_JOB_ID="123", CUDA_VISIBLE_DEVICES="0,1"):
            result = self.execute(action="exec", broker=False, cmd="echo should-not-run")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Slurm GPU mapping", result.stdout)
            result = self.execute(action="exec", broker=False, gpus="0,1", cmd='echo "$CUDA_VISIBLE_DEVICES"')
            self.assertEqual(result.stdout.strip(), "0,1")

    def test_isolated_ssh_no_replay(self):
        profile = ctl.RuntimeProfile({"isolation": {"enabled": True, "workspace_root": str(self.p)}})
        profile.isolated_tmp_dir = self.p / "tmp"
        node = {"sim": {"user": "owner", "ip": "127.0.0.7"}}
        auth = "owner@127.0.0.7: Permission denied"
        with patch.object(ctl, "NODES", node), patch.object(ctl, "PROFILE", profile), patch.object(
            ctl, "local_node_name", return_value="local"
        ), patch.object(ctl, "AGENT_CRED_FILE", self.control), patch.object(
            ctl.subprocess, "run"
        ) as run, patch.dict(os.environ, MOCK_PRIVATE_VALUE="sensitive-value"):
            for code, error in ((1, auth), (255, "Permission denied"), (255, auth + " no active jobs on this node")):
                run.reset_mock()
                run.return_value = subprocess.CompletedProcess([], code, "", error)
                self.assertEqual(ctl.run_on_node("sim", "echo once", timeout=55).returncode, code)
                self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.kwargs["timeout"], 55)
            payload = base64.b64decode(run.call_args.args[0][-1].split()[1]).decode()
            self.assertIn("HOME=" + str(profile.agy_home), payload)
            self.assertIn("TMPDIR=" + str(profile.isolated_tmp_dir), payload)
            self.assertNotIn("sensitive-value", payload)
            self.assertIn("echo once", payload)
