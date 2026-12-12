import hashlib, json, os, sys, tempfile, unittest, subprocess
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_evidence as e
from research_state import save
from ar_config import get_runtime_profile


class Evidence(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=get_runtime_profile().ensure_isolated_tmp())
        self.addCleanup(tmp.cleanup)
        workspace = Path(tmp.name) / "workspace"
        self.p = p = workspace / "project"
        p.mkdir(parents=True)
        cfg = workspace / "cluster.json"
        cfg.write_text(json.dumps({"isolation": {"enabled": True, "workspace_root": str(workspace)}}))
        for mocked in (patch.dict(os.environ, AUTO_RESEARCH_CLUSTER_CONFIG=str(cfg),
                                  AR_STATE_HOME=str(workspace / "state")),
                       patch.object(e, "HUB_ROOT", workspace)):
            mocked.start()
            self.addCleanup(mocked.stop)
        (p / "docs").mkdir()
        (p / "runs").mkdir()
        (p / "docs/report.md").write_text("win=12\napi_key=unsafe\n")
        (p / "docs/leak.md").symlink_to(p / "docs/report.md")
        save(p / "runs/stats.json", dict(score=12, holdout=dict(score=10), ref="text"))
        self.g = dict(
            evidence_files=[
                "docs/report.md",
                "docs/leak.md",
                "runs/stats.json",
                "../hidden.md",
            ]
        )

    def test_recall_and_boundaries(self):
        rows = [
            dict(
                exp_id="x" + str(i),
                parent_id="x0" if i == 20 else "-",
                config_summary="",
                primary_metric="m",
            )
            for i in range(21)
        ]
        self.assertEqual(e.recall(rows)[0]["exp_id"], "x0")
        pack = e.build(self.p, self.g, rows)
        self.assertEqual(
            e.lookup(pack, "find_experiments", dict(query="x0"))["hits"][-1], rows[0]
        )
        self.assertEqual(len(pack["sources"]), 2)
        self.assertEqual(pack["sources"]["s2"]["lines"], ["score=12"])
        self.assertNotIn("unsafe", str(pack))
        with self.assertRaises(KeyError):
            e.lookup(pack, "read_source", dict(source="../file"))

    def test_stale(self):
        with patch.object(e, "state_dir", return_value=self.p):
            save(
                self.p / "attempts/x.json",
                dict(experiment=dict(exp_id="x"), files={"runs/stats.json": "bad"}),
            )
            pack = e.build(self.p, {}, [dict(exp_id="x")])
            self.assertEqual(pack["unavailable"], ["x"])
            self.assertFalse(pack["sources"])

    def test_stdio_and_trace(self):
        save(self.p / "evidence.json", e.build(self.p, self.g, []))
        q = dict(
            id=1,
            method="tools/call",
            params=dict(name="read_source", arguments=dict(source="s1")),
        )
        res = subprocess.check_output(
            [sys.executable, e.__file__, str(self.p)],
            text=True,
            input=json.dumps(q) + "\n",
        )
        self.assertIn("win=12", res)
        self.assertNotIn("win=12", (self.p / "reads.jsonl").read_text())

    def test_paired_statistics(self):
        import paired_evidence as paired

        sources = {}
        for i, arm in enumerate("ABCD"):
            data = dict(
                dev=[dict(id="a", score=i, transcript="secret"), dict(id="b", score=i)],
                blind=[dict(id="x", score=3)],
            )
            sources[arm] = dict(
                samples=paired.index(data, e.DENY),
                arm=arm,
                seed=42,
                exp_id=arm,
                protocol="matched",
                lines=[],
            )
        self.assertNotIn("secret", str(sources))
        self.assertNotIn("blind", str(sources))
        self.assertNotIn("samples", str(e.catalog(dict(sources=sources))))

        def run(arms):
            return e.lookup(
                dict(sources=sources),
                "paired_statistics",
                dict(arms=arms, split="dev", metric="score"),
            )["hits"][0]

        self.assertEqual(run("A,B,C,D")["delta"], 0)
        self.assertEqual(run("A,B")["item_percentile_95"], [-1, -1])
        sources["B"]["seed"] = 43
        with self.assertRaises(ValueError):
            run("A,B")
        sources["B"]["seed"] = 42
        sources["B"]["samples"]["dev"].popitem()
        with self.assertRaises(ValueError):
            run("A,B")
        self.assertFalse(paired.index(dict(dev=[dict(id="x"), dict(id="x")]), e.DENY))

    def test_soft_budget_and_comparison(self):
        pack = e.build(self.p, self.g, [])
        pack.update(call_limit=1, read_bytes=1, soft_budget=True)
        save(self.p / "evidence.json", pack)
        q = dict(
            id=1,
            method="tools/call",
            params=dict(
                name="compare_metrics", arguments=dict(query="score", sources="s2")
            ),
        )
        raw = subprocess.check_output(
            [sys.executable, e.__file__, str(self.p)],
            text=True,
            input=(json.dumps(q) + "\n") * 160,
        )
        self.assertEqual(raw.count("score=12"), 160)
        self.assertEqual(raw.count("Estimated read budget reached"), 1)
        self.assertEqual(len((self.p / "reads.jsonl").read_text().splitlines()), 160)

    def test_explicit_active_reports_only(self):
        p = self.p
        md = "reports/active/R1/SUMMARY.md"
        data = "reports/active/R1/summary.json"
        ignored = "reports/active/R1/other.md"
        archived = "reports/archive/R1/summary.json"
        save(p / data, {"accuracy": 0.6, "held_out": {"score": 1}})
        save(p / archived, {"stale": 1})
        (p / md).write_text("measured=4\npassword=unsafe\nblind score=42\n")
        (p / ignored).write_text("unregistered")
        with self.assertRaises(ValueError):
            e.allowed(p, ignored)
        pack = e.build(p, {"evidence_files": [md, data, archived]}, [])
        self.assertEqual([s["file"] for s in pack["sources"].values()], [md, data])
        self.assertIn("measured=4", str(pack))
        self.assertEqual(pack["sources"]["s2"]["lines"], ["accuracy=0.6"])
        self.assertNotIn("unsafe", str(pack))
        self.assertNotIn("score=42", str(pack))

    def test_runs_mount_and_metadata_boundaries(self):
        p = self.p
        mount = p.parent / "scratch"
        (p / "runs").rename(mount)
        (p / "runs").symlink_to(mount, target_is_directory=True)
        self.assertEqual(e.allowed(p, "runs/stats.json"), mount / "stats.json")
        for root in (p.parent.parent, p.parent / "vault", p.parent / ".ssh"):
            (p / "runs").unlink()
            (p / "runs").symlink_to(root, target_is_directory=True)
            save(root / "stats.json", {"value": 10})
            with self.assertRaises(ValueError):
                e.allowed(p, "runs/stats.json")
        (p / "reads.jsonl").symlink_to(p.parent.parent / "other")
        save(p / "evidence.json", {})
        with self.assertRaises(ValueError):
            e.serve(p)
        self.assertFalse((p.parent.parent / "other").exists())

    def test_registered_summaries_need_ledger_and_digest(self):
        p = self.p
        cfg = p.parent / "config/evidence.local.json"
        name = "reports/active/R2/summary.json"
        rows = [dict(exp_id="known")]
        save(p / name, {"score": 1, "blind": {"score": 2}, "password": 123,
                        "description": "not a number", "dev": [{"id": 1, "value": 2}]})
        digest = hashlib.sha256((p / name).read_bytes()).hexdigest()
        item = dict(exp_id="known", file=name, sha256=digest,
                    arm="A", protocol="demo", seed=42)

        def build(*entries):
            save(cfg, {str(p): entries})
            return e.build(p, {}, rows)

        with patch.object(e, "state_dir", return_value=p):
            save(p / "attempts/old.json", dict(experiment=rows[0], files={name: digest}))
            self.assertFalse(build()["sources"])
        self.assertFalse(build(dict(item, exp_id="missing"))["sources"])
        for bad in (None, "", "bad", "a" * 64):
            self.assertFalse(build(dict(item, sha256=bad))["sources"])
        pack = build(item)
        self.assertEqual(pack["sources"]["s1"]["exp_id"], "known")
        self.assertEqual(pack["sources"]["s1"]["lines"], ["score=1"])
        self.assertNotIn("samples", pack["sources"]["s1"])
        self.assertNotIn("not a number", str(pack))
        self.assertFalse(build(item, dict(item, sha256="f" * 64))["sources"])
        save(p / name, {"score": 99})
        stale = build(item)
        self.assertFalse(stale["sources"])
        self.assertEqual(stale["unavailable"], ["known"])
        self.assertFalse(e.build(p, dict(evidence_files=[name]), rows)["sources"])

    def test_registered_reports_are_narrowly_scoped(self):
        p = self.p
        for name in ("reports/active/R2/SUMMARY.md", "reports/active/R2/stats.json",
                     "reports/archive/R2/summary.json", "reports/active/R2/dev/summary.json",
                     "reports/active/blind/summary.json", "reports/active/linked/summary.json"):
            if "linked" in name:
                (p / name).parent.mkdir(parents=True)
                (p / name).symlink_to(p / "runs/stats.json")
            else:
                save(p / name, {"score": 1})
            digest = hashlib.sha256((p / name).read_bytes()).hexdigest()
            pin = dict(exp_id="known", file=name, sha256=digest)
            save(p.parent / "config/evidence.local.json", {str(p): [pin]})
            self.assertFalse(e.build(p, {}, [dict(exp_id="known")])["sources"], name)

    def test_public_markdown_hides_sensitive_blocks(self):
        name = "reports/active/R3/SUMMARY.md"
        path = self.p / name
        path.parent.mkdir(parents=True)
        path.write_text(
            "## 盲测\nscore=77\n### details\nscore=88\n## Public\nscore=55\n"
            "|split|sealed|\n|---|---|\n|dev|hidden|\nTOKEN=unsafe\n"
            "-----BEGIN " "PRIVATE KEY-----\nplaceholder\n-----END " "PRIVATE KEY-----\n",
            encoding="utf-8",
        )
        pack = e.build(self.p, dict(evidence_files=[name]), [])
        lines = pack["sources"]["s1"]["lines"]
        self.assertIn("score=55", lines)
        for hidden in ("score=77", "score=88", "hidden", "unsafe", "placeholder"):
            self.assertNotIn(hidden, str(lines))
