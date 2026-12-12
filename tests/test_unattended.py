"""The CLI policy used in production must match what receipts claim."""

import os, sys, unittest, tempfile
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_cycle as c
import ar_config
from research_state import GOAL, read, save, version


class Autonomy(unittest.TestCase):
    def test_installation_default_and_local_override(self):
        with tempfile.TemporaryDirectory(dir=ar_config.get_runtime_profile().ensure_isolated_tmp()) as tmp:
            root = Path(tmp)
            with patch.object(ar_config, "HUB_ROOT", root), patch.object(
                ar_config, "__file__", str(root / "scripts/ar_config.py")
            ):
                cfg = root / "config/autonomy.local.json"
                cfg.parent.mkdir()
                self.assertTrue(ar_config.autonomous_tools())
                for value in (False, 1, "true", None):
                    save(cfg, dict(full_access=value))
                    self.assertFalse(ar_config.autonomous_tools())
                save(cfg, dict(full_access=True))
                self.assertTrue(ar_config.autonomous_tools())
                cfg.write_text("{")
                self.assertFalse(ar_config.autonomous_tools())
                project_cfg = root / "project/config/autonomy.local.json"
                save(project_cfg, dict(full_access=True))
                cfg.unlink()
                cfg.symlink_to(project_cfg)
                self.assertFalse(ar_config.autonomous_tools())
                cfg.unlink()
                save(cfg, dict(full_access=False))
                with patch.object(ar_config, "HUB_ROOT", root / "project"):
                    self.assertFalse(ar_config.autonomous_tools())

    def test_manual_thread_permissions(self):
        m = c.bridge
        with tempfile.TemporaryDirectory(dir=ar_config.get_runtime_profile().ensure_isolated_tmp()) as tmp:
            p = Path(tmp)
            goal = dict(active=True, goal_version=1)
            save(p / GOAL, goal)
            info = dict(window=272000, model=m.run_settings({})[0], goal_revision=version(goal))
            with patch.object(m, "autonomous_tools", return_value=True), patch.object(
                m.windows, "previous", return_value=info
            ), patch.object(m.runtime, "client_scope", return_value=(tmp, {})), patch.object(
                m, "find_codex_bin", return_value="codex"
            ), patch.object(m, "start_codex_job") as job, patch.object(
                m, "await_job_with_progress", return_value=("ok", False)
            ), patch.object(m, "prepare_codex_exec_flags", return_value=[]), patch.object(
                m.tempfile, "mkdtemp", return_value=tmp
            ):
                for prior, extra, expected in (
                    ("danger-full-access", {}, "danger-full-access"),
                    ("danger-full-access", {"writable": False}, "read-only"),
                    ("read-only", {}, "read-only"),
                ):
                    info["sandbox_mode"] = prior
                    args = dict(cwd=tmp, thread_id="fixture", prompt="verify", **extra)
                    self.assertEqual(m.handle_astra_resume(args), ("ok", False))
                    self.assertEqual(job.call_args.kwargs["sandbox_label"], expected)
                self.assertTrue(m.handle_astra_resume(dict(args, writable=True))[1])

    def test_batch_worker_drops_carbon_credentials(self):
        names = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTIGRAVITY_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS")
        with patch.dict(os.environ, {name: "offline" for name in names}):
            env = c.bridge.codex_environment(ar_config.get_runtime_profile())
            self.assertFalse(set(names).intersection(env))
            self.assertEqual(Path(env["TMPDIR"]), ar_config.get_runtime_profile().ensure_isolated_tmp())

    def test_actual_command(self):
        for role in (
            "analysis",
            "design",
            "challenge",
            "review_methods",
            "review_generalization",
        ):
            with self.subTest(
                role=role
            ), tempfile.TemporaryDirectory(dir=ar_config.get_runtime_profile().ensure_isolated_tmp()) as tmp, patch.object(
                c, "autonomous_tools", return_value=True
            ), patch.object(
                c.bridge, "find_codex_bin", return_value="codex"
            ), patch.object(
                c.bridge, "start_codex_job"
            ) as job, patch.object(c, "get_runtime_profile", return_value=SimpleNamespace(
                use_node_local_sqlite=False, ensure_isolated_tmp=lambda: Path(tmp)
            )), patch.object(
                c.tempfile, "mkdtemp", return_value=tmp
            ):
                c.launch(Path(tmp), role, "test", "key")
                data = job.call_args.kwargs
                cmd = data["cmd"]
                self.assertIn('approval_policy="never"', cmd)
                if role.startswith("review_"):
                    self.assertEqual(data["sandbox_label"], "read-only")
                    self.assertIn("features.apps=false", cmd)
                    self.assertNotIn("mcp_servers.evidence", str(cmd))
                    self.assertIn("shell_tool", cmd)
                else:
                    self.assertIn('sandbox_mode="danger-full-access"', cmd)
                    self.assertNotIn("features.apps=false", cmd)
                    self.assertTrue(read(Path(tmp) / "evidence.json")["soft_budget"])
                    self.assertIn('web_search="live"', cmd)
                    self.assertNotIn("--disable", cmd)
                    self.assertTrue(
                        any('default_tools_approval_mode="approve"' in x for x in cmd)
                    )
                    self.assertEqual(data["sandbox_label"], "danger-full-access")
