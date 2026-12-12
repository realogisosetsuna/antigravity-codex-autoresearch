"""The CLI policy used in production must match what receipts claim."""

import sys, unittest, tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_cycle as c
import ar_config
from research_state import save


class Autonomy(unittest.TestCase):
    def test_default_off_and_explicit_consent(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            ar_config, "HUB_ROOT", Path(tmp)
        ):
            self.assertFalse(ar_config.autonomous_tools())
            save(Path(tmp) / "config/autonomy.local.json", dict(full_access=True))
            self.assertTrue(ar_config.autonomous_tools())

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
            ), tempfile.TemporaryDirectory() as tmp, patch.object(
                c, "autonomous_tools", return_value=True
            ), patch.object(
                c.bridge, "find_codex_bin", return_value="codex"
            ), patch.object(
                c.bridge, "start_codex_job"
            ) as job, patch.object(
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
