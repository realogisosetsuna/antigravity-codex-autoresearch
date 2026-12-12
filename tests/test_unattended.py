"""The CLI policy used in production must match what receipts claim."""

import os, sys, unittest, tempfile
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_cycle as c
import ar_config
from research_state import save


class Autonomy(unittest.TestCase):
    def test_default_off_and_explicit_consent(self):
        with tempfile.TemporaryDirectory(dir=ar_config.get_runtime_profile().ensure_isolated_tmp()) as tmp:
            root = Path(tmp)
            profile = SimpleNamespace(isolated_mode=False)
            with patch.object(ar_config, "HUB_ROOT", root), patch.object(
                ar_config, "__file__", str(root / "scripts/ar_config.py")
            ), patch.object(ar_config, "get_runtime_profile", return_value=profile), patch.object(
                ar_config, "_detect_default_isolated_root", return_value=None
            ):
                self.assertFalse(ar_config.autonomous_tools())
                save(root / "config/autonomy.local.json", dict(full_access=True))
                self.assertTrue(ar_config.autonomous_tools())
                profile.isolated_mode = True
                self.assertFalse(ar_config.autonomous_tools())
                profile.isolated_mode = False
                with patch.object(ar_config, "_detect_default_isolated_root", return_value=root):
                    self.assertFalse(ar_config.autonomous_tools())
                with patch.object(ar_config, "HUB_ROOT", root / "project"):
                    save(root / "project/config/autonomy.local.json", dict(full_access=True))
                    self.assertFalse(ar_config.autonomous_tools())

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
            ) as job, patch.object(c.bridge, "prepare_codex_exec_flags", return_value=["--no-daemon"]), patch.object(
                c.tempfile, "mkdtemp", return_value=tmp
            ):
                c.launch(Path(tmp), role, "test", "key")
                data = job.call_args.kwargs
                cmd = data["cmd"]
                self.assertIn('approval_policy="never"', cmd)
                if role.startswith("review_"):
                    self.assertEqual(data["sandbox_label"], "read-only")
                    self.assertNotIn("mcp_servers.evidence", str(cmd))
                    self.assertIn("shell_tool", cmd)
                else:
                    self.assertIn('sandbox_mode="danger-full-access"', cmd)
                    self.assertIn('web_search="live"', cmd)
                    self.assertNotIn("--disable", cmd)
                    self.assertTrue(
                        any('default_tools_approval_mode="approve"' in x for x in cmd)
                    )
                    self.assertEqual(data["sandbox_label"], "danger-full-access")
