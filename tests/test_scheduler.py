import contextlib, io, json, os, sys, tempfile, unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from ar_config import get_runtime_profile
import hypothesis_ctl as h


class Scheduler(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(dir=get_runtime_profile().ensure_isolated_tmp())
        self.addCleanup(d.cleanup)
        self.p = p = Path(d.name) / "workspace"
        p.mkdir()
        cfg = p.parent / "cluster.json"
        cfg.write_text(json.dumps({"isolation": {"enabled": True, "workspace_root": str(p)}}))
        mock_env = patch.dict(os.environ, AUTO_RESEARCH_CLUSTER_CONFIG=str(cfg), AR_STATE_HOME=str(p / "priv"),
                              AUTO_RESEARCH_HOME=str(ROOT))
        mock_env.start()
        self.addCleanup(mock_env.stop)
        self.g = dict(goal_version=1, active=True)
        h.save(p / h.GOAL, self.g)
        self.t = h.read(ROOT / "templates" / h.TREE)
        self.t["history"] = [dict(status="full_good")] * 48
        h.save(p / h.TREE, self.t)
        self.c = dict(
            dict.fromkeys(h.FIELDS, "A"),
            id="one",
            family="loss",
            stage="subset",
            prediction="+1",
            alternative_prediction="-1",
            alternative="B",
            min_effect=1,
            gpu_hours=1,
            complexity=1,
        )
        self.plan = dict(
            compare=dict.fromkeys(h.OPTIONS, "reason"),
            choice="discriminate",
            candidates=[self.c],
        )
        for m in (
            patch.object(h, "request_design", return_value="job"),
            patch.object(
                h.astra,
                "receipt",
                side_effect=lambda *a: dict(
                    state="SUCCEEDED", last_message=json.dumps(self.plan)
                ),
            ),
        ):
            m.start()
            self.addCleanup(m.stop)

    def op(self, name, **data):
        return h.control(self.p, name, h.control(self.p)["token"], data)

    def start(self):
        self.op("generate")
        r = self.op("collect")
        self.assertEqual(r["action"], "reserve")
        return self.op("reserve", id=self.c["id"])

    def verdict(self, v, **extra):
        return self.op(
            "verdict", id=self.c["id"], verdict=v, reason="evidence", **extra
        )

    def test_both_workflows_and_cap(self):
        self.assertEqual(h.control(self.p)["winners"], [])
        h.save(self.p / h.TREE, dict(self.t, max_evolution_rounds=0))
        for file in ("evolutionary_discovery_wave", "dual_hypothesis_tournament"):
            path = ROOT / "workflows" / (file + ".py")
            with contextlib.redirect_stdout(io.StringIO()) as f:
                exec(
                    path.read_text(),
                    dict(__file__=str(path), args=dict(project_dir=str(self.p))),
                )
            self.assertEqual(json.loads(f.getvalue()), h.control(self.p))
        h.request_design.assert_not_called()

    def test_pending_and_caps(self):
        old = h.control(self.p)
        self.assertEqual(self.start()["action"], "wait")
        with self.assertRaisesRegex(ValueError, "stale"):
            h.control(self.p, "generate", old["token"])
        self.assertEqual(self.verdict("infra")["budget"]["repairs"], 2)
        self.assertEqual(self.verdict("validation")["action"], "wait")
        self.verdict("engineer")
        self.verdict("engineer")
        with self.assertRaisesRegex(ValueError, "limit"):
            self.verdict("engineer")
        self.verdict("abandon")
        (self.p / h.LEDGER).write_text("new evidence")
        self.c["id"] = "other_name"
        self.assertEqual(self.start()["budget"]["rounds"], 2)
        with self.assertRaisesRegex(ValueError, "limit"):
            self.verdict("engineer")

    def test_identical_predictions_and_cost(self):
        self.plan["candidates"].append(
            dict(self.c, gpu_hours=2, id="expensive", novelty_score=10)
        )
        self.assertEqual(
            h.check_proposal(self.plan, dict(trials={}), False)[0]["id"], "one"
        )
        self.c["prediction"] = "-1"
        with self.assertRaises(ValueError):
            h.check_proposal(self.plan, dict(trials={}), False)

    def test_stalls_require_independent_challenge(self):
        for i in range(2):
            self.c["id"] = f"name{i}"
            self.start()
            (self.p / h.LEDGER).write_text(str(i))
            with patch.object(
                h,
                "trial_by_id",
                return_value=({"parent_id": self.c["id"], "tier": "subset"}, {}),
            ):
                view = self.verdict("inconclusive", results=[str(i)])
        self.assertEqual(view["action"], "challenge")
        self.c["id"] = "discriminator"
        self.start()
        self.assertTrue(h.request_design.call_args.args[3])
        self.assertEqual(self.verdict("abandon")["action"], "stop")

    def test_changed_evidence_invalidates_reservation(self):
        self.op("generate")
        before = self.op("collect")
        (self.p / h.LEDGER).write_text("new")
        with self.assertRaises(ValueError):
            h.control(self.p, "reserve", before["token"], {"id": "one"})
        self.assertEqual(h.control(self.p)["action"], "propose")

    def test_private_paths_and_tree_symlinks(self):
        tree = self.p / h.TREE
        outside = self.p.parent / h.TREE
        tree.rename(outside)
        tree.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "outside isolated workspace"):
            h.control(self.p)
        tree.unlink()
        outside.rename(tree)
        lock = h.state_dir(self.p) / ".tree.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.symlink_to(self.p.parent / "foreign-lock")
        with self.assertRaisesRegex(ValueError, "outside isolated workspace"):
            h.control(self.p)
        self.assertFalse((self.p.parent / "foreign-lock").exists())

    def test_workflow_preview_without_dunder_file(self):
        before = (self.p / h.TREE).read_bytes()
        for file in ("evolutionary_discovery_wave", "dual_hypothesis_tournament"):
            path = ROOT / "workflows" / (file + ".py")
            with contextlib.redirect_stdout(io.StringIO()) as f, patch.object(sys, "path", sys.path.copy()):
                exec(path.read_text(), dict(args={"generate": False}, WORKSPACES=[str(self.p)]))
            self.assertEqual(json.loads(f.getvalue())["action"], "propose")
        self.assertEqual((self.p / h.TREE).read_bytes(), before)
        h.request_design.assert_not_called()

    def test_isolated_implementation_once(self):
        with patch.object(
            h.astra.bridge, "check_git_state", return_value=(True, True)
        ), patch.object(
            h.astra.bridge, "is_forbidden_write_dir", return_value=None
        ), patch.object(
            h.astra.bridge, "handle_astra_code", return_value="work"
        ) as submit:
            with self.assertRaises(ValueError):
                self.op("implement", id="one")
            self.start()
            result = self.op("implement", id="one")
            self.assertEqual(result["implementation"]["one"]["job_id"], "work")
            with self.assertRaises(ValueError):
                self.op("implement", id="one")
            submit.assert_called_once()
            self.assertTrue(submit.call_args.args[0]["use_worktree"])
            self.assertEqual(
                submit.call_args.args[0]["enable_network"], h.astra.autonomous_tools()
            )

    def test_cross_phase_goal_update_preserves_registered_trials(self):
        import subprocess

        art = self.p / "runs" / "m.json"
        art.parent.mkdir(parents=True, exist_ok=True)
        art.write_text('{"score": 0.91}\n')
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts/log_experiment.py"),
                "--project-dir",
                str(self.p),
                "--exp-id",
                "exp_phase1",
                "--tier",
                "baseline_full",
                "--hypothesis",
                "Phase 1 anchor",
                "--metric",
                "score=0.91",
                "--decision",
                "baseline",
                "--seed",
                "42",
                "--evidence-file",
                "runs/m.json",
            ],
            check=True,
            capture_output=True,
        )
        # Advance RESEARCH_GOAL.json to a new phase/version + enable peer review gate
        updated_goal = dict(
            self.g,
            goal_version=2,
            current_phase="Phase 2 Paper & Ablation",
            quality_gates={"require_peer_review": True},
        )
        h.save(self.p / h.GOAL, updated_goal)
        row, attempt = h.trial_by_id(self.p, "exp_phase1", h.version(updated_goal))
        self.assertEqual(row["exp_id"], "exp_phase1")
        self.assertEqual(attempt["seed"], "42")

        # Tampering with artifact on disk must still be rejected
        art.write_text('{"score": 0.99}\n')
        with self.assertRaisesRegex(ValueError, "artifact changed"):
            h.trial_by_id(self.p, "exp_phase1", h.version(updated_goal))
