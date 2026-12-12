import os, sys, unittest, tempfile, json
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import review_evidence as v
import decision_replay as replay


class Review(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.p = p = Path(d.name)
        env = patch.dict(os.environ, AR_STATE_HOME=str(p / "private"))
        env.start()
        self.addCleanup(env.stop)
        self.g = dict(
            active=True,
            objective="o",
            goal_version=1,
            quality_gates=dict(require_peer_review=True),
        )
        v.save(p / v.GOAL, self.g)
        (p / "paper").mkdir()
        self.ms = p / "paper/main.tex"
        self.ms.write_text("Paper")
        self.vote = dict(score=3, issues=[], rationale="no evidence")
        self.votes = {k: self.vote for k in v.ROLES}
        self.item = dict(
            id="a",
            claim="C",
            kind="wording",
            description="d",
            changes_decision=True,
            critical=True,
            resolution="",
        )

    def test_scores_and_unresolved(self):
        self.assertEqual(v.evaluate(self.votes, {}, 7.5)["avg_score"], 3)
        for value in (float("nan"), 11, 0, True):
            self.vote["score"] = value
            with self.assertRaises(ValueError):
                v.evaluate(self.votes, {}, 7.5)
        self.vote.update(score=10, issues=[self.item])
        r = v.evaluate(self.votes, {}, 7.5)
        self.assertEqual(r["outcome"], "redesign")
        self.assertFalse(r["consider_only"])
        self.vote["issues"] = []
        self.assertTrue(v.evaluate(self.votes, r["issues"], 7.5)["critical"])

    def test_host_round_cap_and_stale(self):
        def receipt(p, e):
            return dict(
                state="SUCCEEDED",
                thread_id=e["role"],
                commands_count=0,
                tool="astra_consult",
                sandbox_mode="read-only",
                model=v.astra.MODEL,
                last_message=json.dumps(self.vote),
            )

        row = dict(
            exp_id="e", primary_metric="x", config_summary="c", guardrail_metrics="ok"
        )
        with patch.object(
            v.astra, "launch", side_effect=["A", "B", "C", "D"]
        ) as launch, patch.object(
            v.astra, "receipt", side_effect=receipt
        ), patch.object(
            v, "trial_by_id", return_value=(row, dict(files={"a": "sha"}))
        ):
            args = dict(experiments=["e"])
            v.peer(self.p, args)
            r = v.peer(self.p, args)
            self.assertEqual(r["avg_score"], 3)
            v.save(self.p / v.PEER, dict(r, avg_score=9.5, outcome="sufficient"))
            self.assertTrue(v.check(self.p, self.g))
            self.vote["score"] = 9
            self.ms.write_text("new")
            args["round_idx"] = 2
            v.peer(self.p, args)
            v.peer(self.p, args)
            self.assertFalse(v.check(self.p, self.g))
            self.ms.write_text("newer")
            self.assertTrue(v.check(self.p, self.g))
            with self.assertRaises(ValueError):
                v.peer(self.p, dict(args, round_idx=3))
            self.assertEqual(launch.call_count, 4)

    def test_attribution_requires_pairs(self):
        data = {
            f"{i}{s}": dict(
                dict.fromkeys(v.MATCH, "x"), seed=s, factors={"m": i}, value=i
            )
            for i in (0, 1)
            for s in (1, 2)
        }
        spec = dict(
            claim="C", factor="m", minimum=0.5, direction="higher", pairs=[["01", "11"]]
        )
        with patch.object(v, "observation", side_effect=lambda p, i, r: data[i]):
            self.assertEqual(v.estimate(self.p, "r", spec)["verdict"], "uncertain")
            spec["pairs"].append(["02", "12"])
            self.assertEqual(v.estimate(self.p, "r", spec)["verdict"], "supports")
            data["02"]["budget"] = 0
            self.assertEqual(
                v.attribution(self.p, [spec])["results"][0]["verdict"], "uncertain"
            )

    def test_blind_replay(self):
        case = dict(
            cutoff=1,
            reference=["stop", "narrow"],
            rubric="fixed",
            objective="test",
            constraints=["bound"],
            observations=[
                dict(at=1, control="A", measurement="x", decision="leak"),
                dict(at=2, control="future", measurement="x"),
            ],
        )
        packet = replay.run("case", "freeze", case)
        for word in ("future", "leak", "reference", "cutoff"):
            self.assertNotIn(word, json.dumps(packet))
        with self.assertRaises(ValueError):
            replay.run("case", "freeze", case)
        answer = replay.run(
            "case", "answer", dict(arm="secret", choice="stop", reason="no effect")
        )
        self.assertNotIn("arm", answer)
        for n in range(2):
            replay.run(
                "case",
                "rate",
                dict(
                    answer, rater=str(n), checks=dict.fromkeys(replay.MEASURES, bool(n))
                ),
            )
        self.assertEqual(
            len(replay.run("case", "report", answer)["disagreement"]),
            len(replay.MEASURES),
        )
