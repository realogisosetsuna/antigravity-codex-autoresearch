"""Offline checks for window selection, per-thread continuity and numeric-only telemetry."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "mcp"), str(ROOT / "scripts")]
from ar_config import get_runtime_profile
import astra_context as ctx
import codex_astra_mcp as m
from research_state import save

MODEL = "gpt-6.3-astra"
LIMITS = {
    "slug": MODEL,
    "context_window": 272000,
    "max_context_window": 872000,
    "effective_context_window_percent": 95,
}


class WindowTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(dir=get_runtime_profile().ensure_isolated_tmp())
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.codex_home = self.root / "codex"
        conf = self.root / "cluster.json"
        save(conf, {"isolation": {"enabled": True, "workspace_root": str(self.root),
              "codex_home": str(self.codex_home), "node_local_base": str(self.root / "node"),
              "stage_codex_binary_to_local_disk": False}})
        for mock in (
            patch.object(ctx, "HUB_ROOT", self.root),
            patch.dict(os.environ, CODEX_HOME=str(self.root / "other"),
                       AUTO_RESEARCH_CLUSTER_CONFIG=str(conf), AR_STATE_HOME=str(self.root / "state")),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        self.cache = self.codex_home / "models_cache.json"
        save(self.cache, {"models": [LIMITS]})

    def plan(self, profile=None, amount=0, joint=True, thread=None, **kw):
        args = {
            "context_budget": {
                "evidence": {"results": amount},
                "requires_joint_context": joint,
            },
            **kw,
        }
        if profile is not None:
            args["context_profile"] = profile
        return ctx.decide(args, MODEL, "", self.project, "client", thread)

    def test_auto_and_boundary(self):
        baseline = self.plan()
        self.assertEqual(baseline["profile"], "auto")
        count = 180880 - baseline["estimated_tokens"]
        self.assertEqual(self.plan("auto", count)["requested_window"], 272000)
        self.assertEqual(self.plan("auto", count + 1)["requested_window"], 872000)
        self.assertEqual(self.plan(None, count + 1)["requested_window"], 872000)
        for profile in ("inherit",):
            shadow = self.plan(profile, count + 1)
            self.assertIsNone(shadow["requested_window"])
            self.assertEqual(shadow["suggested"], "extended")
        self.assertEqual(self.plan("auto", 200000, False)["suggested"], "split")
        self.assertEqual(self.plan("auto", 200000, False)["requested_window"], 272000)
        self.assertEqual(self.plan("standard", 200000)["requested_window"], 272000)
        self.assertEqual(self.plan("extended", 0)["expected_effective"], 828400)
        with self.assertRaisesRegex(ValueError, "Split"):
            self.plan("auto", 900000)
        self.assertIsNone(self.plan("inherit", 900000)["requested_window"])
        with self.assertRaisesRegex(ValueError, "Split"):
            self.plan("auto", 320000, False)

    def test_project_policy_and_call_precedence(self):
        path = self.root / "config/context.local.json"
        save(path, {"default": "standard", "projects": {str(self.project): "auto"}})
        self.assertEqual(self.plan(None, 180000)["requested_window"], 872000)
        self.assertIsNone(self.plan("inherit", 180000)["requested_window"])
        self.assertEqual(self.plan("standard", 180000)["requested_window"], 272000)
        self.assertEqual(ctx.policy(self.root), "standard")
        path.write_text("{")
        self.assertIsNone(self.plan()["requested_window"])
        self.assertEqual(self.plan("standard")["requested_window"], 272000)

    def test_effort_does_not_affect_context(self):
        for effort in ("high", "ultra", "persistent"):
            self.assertEqual(
                self.plan("auto", 1, reasoning_effort=effort)["requested_window"],
                272000,
            )
            self.assertEqual(
                self.plan("auto", 200000, reasoning_effort=effort)["requested_window"],
                872000,
            )

    def test_limits_missing_or_other_model(self):
        self.assertIsNone(ctx.limits("another-model"))
        for text in (
            "invalid",
            "{}",
            json.dumps({"models": [dict(LIMITS, max_context_window=0)]}),
        ):
            self.cache.write_text(text)
            self.assertEqual(self.plan("extended")["reason"], "missing_model_limits")
            self.assertIsNone(self.plan("auto", 200000)["requested_window"])
        self.cache.unlink()
        self.assertIsNone(self.plan("standard")["requested_window"])

    def test_reject_invalid_hints(self):
        for invalid in (True, -1, "2k", 0.2, 1000000001):
            with self.assertRaises(ValueError):
                self.plan("auto", invalid)
        for invalid in (
            {"private": "raw"},
            {"evidence": {"path": "secret"}},
            {"requires_joint_context": 1},
            [],
        ):
            with self.assertRaises(ValueError):
                self.plan("auto", context_budget=invalid)
        with self.assertRaises(ValueError):
            self.plan("short")

    def test_resume_isolation_and_history(self):
        save(
            ctx.thread_file("client", self.project, "t"),
            dict(model=MODEL, window=872000, history_tokens=211000),
        )
        self.assertEqual(self.plan("auto", thread="t")["requested_window"], 872000)
        self.assertEqual(self.plan(thread="t")["breakdown"]["history"], 211000)
        self.assertIsNone(self.plan(thread="old")["requested_window"])
        self.assertEqual(ctx.previous("another", self.project, "t"), {})
        self.assertEqual(ctx.previous("client", self.root, "t"), {})
        with self.assertRaisesRegex(ValueError, "handoff"):
            self.plan("standard", thread="t")

    def test_usage_filtering(self):
        thread = "01a266f0-0000-7000-8000-000000000000"
        target = self.codex_home / "sessions/2026/12/12" / ("rollout-date-" + thread + ".jsonl")
        target.parent.mkdir(parents=True)

        def event(kind, **kw):
            return json.dumps(
                {
                    "timestamp": "2026-12-11T21:09:49.618Z",
                    "type": "event_msg",
                    "payload": {"type": kind, **kw},
                }
            )

        target.write_text(
            "\n".join(
                [
                    event("task_started"),
                    event("agent_message", text="PRIVATE"),
                    event(
                        "token_count",
                        info=dict(
                            model_context_window=258400,
                            last_token_usage={"total_tokens": 4532},
                        ),
                    ),
                ]
            )
        )
        self.assertIsNone(ctx.session_path("../bad"))
        self.assertEqual(ctx.session_metrics(thread, 2000000000), {})
        plan = self.plan("extended")
        row = dict(
            state="SUCCEEDED",
            context=plan,
            thread_id=thread,
            created_epoch=0,
            owner="client",
            project=str(self.project),
            model=MODEL,
        )
        ctx.finish(row, {"input_tokens": 334, "text": "PRIVATE"})
        self.assertEqual(plan["verification"], "mismatch")
        self.assertEqual(plan["history_tokens"], 4532)
        self.assertNotIn("PRIVATE", json.dumps(plan))
        self.assertEqual(ctx.previous("client", self.project, thread)["window"], 272000)
        target.unlink()
        row["context"] = self.plan("standard")
        ctx.finish(row, {})
        self.assertEqual(row["context"]["verification"], "unknown")

    def test_usage_does_not_double_count_resume(self):
        import datetime

        thread = "01a266f0-0001-7000-8000-000000000001"
        target = self.codex_home / "sessions/2026/12/12" / ("rollout-date-" + thread + ".jsonl")
        target.parent.mkdir(parents=True)

        def usage(second, total):
            return json.dumps(
                dict(
                    timestamp=f"2026-12-11T21:09:{second}Z",
                    type="event_msg",
                    payload=dict(
                        type="token_count",
                        info=dict(total_token_usage={"input_tokens": total}),
                    ),
                )
            )

        target.write_text(usage(10, 13000) + "\n" + usage(30, 27000))
        start = datetime.datetime.fromisoformat("2026-12-11T21:09:20+00:00").timestamp()
        self.assertEqual(
            ctx.session_metrics(thread, start)["turn_usage"]["input_tokens"], 14000
        )

    def test_private_summary(self):
        import context_report

        store = ctx.private_root() / "jobs"
        for i, p in enumerate((self.project, self.root)):
            save(
                store / str(i) / "state.json",
                dict(
                    project=str(p),
                    attempt=1,
                    last_message="PRIVATE",
                    context=dict(
                        profile="auto",
                        observed_effective=258400,
                        turn_usage=dict(input_tokens=1234),
                    ),
                ),
            )
        report = context_report.summary(self.project)
        self.assertEqual(report["jobs"], 1)
        self.assertEqual(report["measured_input_tokens"], 1234)
        self.assertNotIn("PRIVATE", json.dumps(report))

    def test_invalid_budget_does_not_submit(self):
        with patch.object(m.runtime, "submit") as submit, patch.object(m, "find_codex_bin", return_value="fake"):
            with self.assertRaisesRegex(ValueError, "Split or summarize"):
                m.handle_astra_consult(dict(cwd=str(self.project), prompt="test", context_profile="auto",
                                            context_budget={"evidence": {"results": 900000}}))
            submit.assert_not_called()
            self.assertTrue(self.project.is_dir())

    def test_mcp_paths(self):
        submitted = []

        def submit(meta, env, cfg):
            submitted.append((meta, cfg))
            return self.root

        with patch.object(m.runtime, "submit", side_effect=submit), patch.object(
            m, "await_job_with_progress", return_value=("ok", False)
        ), patch.object(m, "check_git_state", return_value=(True, True)), patch.object(
            m, "find_codex_bin", return_value="fake"
        ), patch.object(
            m, "apply_smart_proxy_env"
        ), patch.object(
            m.tempfile, "mkdtemp", return_value=str(self.project)
        ):
            for tool, extra in (
                ("astra_consult", {}),
                ("astra_code", {}),
                ("astra_review", {}),
                ("astra_review", {"focus_prompt": "check"}),
                ("astra_resume", {"thread_id": "t"}),
            ):
                save(
                    ctx.thread_file(m.runtime.client_scope()[0], self.project, "t"),
                    dict(window=872000, model=MODEL),
                )
                args = dict(
                    cwd=str(self.project),
                    prompt="test",
                    **extra,
                    context_profile="extended",
                )
                self.assertFalse(m.TOOL_HANDLERS[tool](args)[1])
                meta, cfg = submitted[-1]
                self.assertEqual(meta["context"]["requested_window"], 872000)
                self.assertEqual(cfg["cmd"].count("model_context_window=872000"), 1)
                self.assertIn('model_reasoning_effort="ultra"', cfg["cmd"])
            self.assertFalse(
                m.handle_astra_consult(dict(cwd=str(self.project), prompt="old"))[1]
            )
            self.assertIn("model_context_window=272000", submitted[-1][1]["cmd"])
