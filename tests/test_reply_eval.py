"""Offline contract tests for scripts/helio-reply-eval.py (M-02)."""
import hermetic  # noqa: F401
import argparse
import json
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
E = runpy.run_path(str(ROOT / "scripts/helio-reply-eval.py"))


class ReplyEvalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cases = self.root / "cases.json"
        self.cases.write_text(json.dumps([
            {"id": "c1", "channel": "#staff", "sender": "Alice",
             "conversation": [{"name": "Alice", "text": "Why did queue stall?"}],
             "facts": ["Queue waits 2m."], "must": ["2m"], "must_not": ["bug"]},
        ]))
        self.p_a = self.root / "a.md"
        self.p_b = self.root / "b.md"
        self.p_a.write_text("prompt A v1")
        self.p_b.write_text("prompt B v1")
        self.out = self.root / "results.jsonl"

    def test_defaults_match_current_lead_model_and_thinking(self):
        cfg = runpy.run_path(str(ROOT / "scripts/helio_config.py"))["defaults"]()
        self.assertEqual(E["LEAD_MODEL"], cfg["HELIO_LEAD_MODEL"])
        self.assertEqual(E["LEAD_THINKING"], cfg["HELIO_LEAD_THINKING"])

    def test_resume_re_runs_when_prompt_content_changes(self):
        calls = []

        def fake_omo(model, thinking, prompt, system_file=None):
            calls.append((model, thinking, system_file.read_text() if system_file else None))
            return "<reply>Queue waits 2m.</reply>"

        args = argparse.Namespace(cases=str(self.cases), prompt=[f"a={self.p_a}"], out=str(self.out),
                                  samples=1, model=E["LEAD_MODEL"], thinking=E["LEAD_THINKING"], parallel=1)
        with patch.dict(E["run"].__globals__, {"omo": fake_omo}):
            E["run"](args)
            self.assertEqual(len(calls), 1)
            E["run"](args)  # identical prompt/model/thinking -> cache hit
            self.assertEqual(len(calls), 1)
            self.p_a.write_text("prompt A v2")
            E["run"](args)  # edited prompt -> MUST regenerate
            self.assertEqual(len(calls), 2)

    def test_judge_rejects_mixed_prompt_fingerprints_and_imbalanced_samples(self):
        self.out.write_text("\n".join([
            json.dumps({"case": "c1", "variant": "a", "sample": 0, "prompt_sha256": "h1", "model": "m", "thinking": "low", "reply": "r1"}),
            json.dumps({"case": "c1", "variant": "a", "sample": 1, "prompt_sha256": "h2", "model": "m", "thinking": "low", "reply": "r2"}),
            json.dumps({"case": "c1", "variant": "b", "sample": 0, "prompt_sha256": "hb", "model": "m", "thinking": "low", "reply": "rb"}),
        ]) + "\n")
        jargs = argparse.Namespace(cases=str(self.cases), results=str(self.out), a="a", b="b",
                                   review=0, judge_model="m", seed=7, parallel=1)
        with self.assertRaisesRegex(SystemExit, "mixed prompt/model/thinking"):
            E["judge"](jargs)

        self.out.write_text("\n".join([
            json.dumps({"case": "c1", "variant": "a", "sample": 0, "prompt_sha256": "h1", "model": "m", "thinking": "low", "reply": "r1"}),
            json.dumps({"case": "c1", "variant": "a", "sample": 1, "prompt_sha256": "h1", "model": "m", "thinking": "low", "reply": "r2"}),
            json.dumps({"case": "c1", "variant": "b", "sample": 0, "prompt_sha256": "hb", "model": "m", "thinking": "low", "reply": "rb"}),
        ]) + "\n")
        with self.assertRaisesRegex(SystemExit, "Incomplete or imbalanced"):
            E["judge"](jargs)

    def test_judge_fails_loudly_when_any_verdict_fails(self):
        case = json.loads(self.cases.read_text())[0]
        self.out.write_text("".join(json.dumps({
            "case": "c1", "variant": name, "sample": 0, "prompt_sha256": name, "model": "m", "thinking": "low",
            "fingerprint": E["sample_fingerprint"](case, name, "m", "low"), "reply": "Queue waits 2m.",
        }) + "\n" for name in ("a", "b")))
        jargs = argparse.Namespace(cases=str(self.cases), results=str(self.out), a="a", b="b",
                                   review=0, judge_model="m", seed=7, parallel=1)
        with patch.dict(E["judge"].__globals__, {"omo": lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))}):
            with self.assertRaisesRegex(SystemExit, "judge call\\(s\\) failed"):
                E["judge"](jargs)
        with patch.dict(E["judge"].__globals__, omo=lambda *_: '{"pass_1":"false","pass_2":true,"better":"tie"}'):
            with self.assertRaisesRegex(SystemExit, "judge call"):
                E["judge"](jargs)
        self.cases.write_text(json.dumps([{**case, "must": ["Updated facts"]}]))
        with self.assertRaisesRegex(SystemExit, "Stale"):
            E["judge"](jargs)


if __name__ == "__main__":
    unittest.main()
