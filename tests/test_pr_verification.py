"""Submit evidence survives publication uncertainty and cannot be rebound by prose."""
from __future__ import annotations
import hermetic  # noqa: F401  # must precede anything that reads HOME or PATH

import json
import runpy
import unittest
import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from plan_fixture import verified_suite
import test_pr_publication as fixtures

V = runpy.run_path(str(fixtures.ROOT / "scripts/helio_pr_verification.py"))


class VerificationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.task = fixtures.PublicationTests()
        self.addCleanup(self.task.doCleanups)
        self.task.setUp()

    def receipt(self, failed: bool = False) -> str:
        suite = verified_suite()
        suite["counts"]["failures"] = int(failed)
        return V["record"](self.task.store, {
            "issue": 7, "branch": "helio/autofix-7", "route": "request",
            "head": self.task.github.head, "base": "b" * 40,
            "authority": V["digest"](json.dumps(self.task.proof, sort_keys=True)),
            "authority_proof": self.task.proof,
            "scope": fixtures.M["digest"](self.task.github.issue["body"]),
            "job": "issue-7", "generation": None,
        }, suite)

    def publish(self, receipt: str) -> str:
        return fixtures.P["publish"](
            self.task.store, 7, "helio/autofix-7", self.task.github.head, self.task.body(),
            "Fix regression", self.task.proof, fixtures.M["digest"](self.task.github.issue["body"]),
            verification=receipt)

    def test_retry_reuses_only_matching_successful_inputs(self):
        import time
        state = self.task.state
        inputs = verified_suite()["inputs"]
        calls = []
        def execute(project, head):
            calls.append(head)
            return {**verified_suite(), "finished_at": time.time(), "inputs": inputs.copy()}
        def run(head="h", fresh=False, scope="scope"):
            return V["retry_suite"](state, 7, state, "main", head, scope, fresh)
        with patch.dict(V["retry_suite"].__globals__, snapshot=lambda *args: inputs, full_suite=execute):
            self.assertEqual(run()["counts"]["run"], 5)
            self.assertIn("reused_at", run())
            self.assertEqual(calls, ["h"])
            inputs["version"] = "different interpreter"
            run()
            run("h2")
            run("h2", True)
            self.assertEqual(calls, ["h", "h", "h2", "h2"])
            with patch.dict(V["retry_suite"].__globals__, full_suite=lambda *_: verified_suite(0)):
                with self.assertRaises(V["Refused"]):
                    run("h2", True)
            run("h2")
            self.assertEqual(len(calls), 5)
            run("h2", scope="revised")
            cache = state / "unit-runs/7.json"
            cache.write_text(cache.read_text().replace('"run": 5', '"run": 42'))
            self.assertEqual(run("h2", scope="revised")["counts"]["run"], 5)
            with patch("time.time", return_value=time.time() + 1801):
                run("h2", scope="revised")
            self.assertEqual(len(calls), 8)

    def test_evidence_is_tied_to_current_pull_scope_and_inputs(self):
        receipt = self.receipt()
        self.publish(receipt)
        with self.task.store.operations() as db:
            url = db.execute("SELECT pr FROM pr_verifications WHERE id=?", (receipt,)).fetchone()[0]
        pull = {"branch": "helio/autofix-7", "head": self.task.github.head, "base": "b" * 40, "url": url}
        scope = fixtures.M["digest"](self.task.github.issue["body"])
        current = V["current_evidence"]
        self.assertEqual(current(self.task.store, 7, pull, scope, [])["counts"]["run"], 5)
        for key in pull:
            with self.assertRaises(V["Refused"]):
                current(self.task.store, 7, {**pull, key: "changed"}, scope, [])
        with self.assertRaises(V["Refused"]):
            current(self.task.store, 7, pull, "changed", [])
        with self.assertRaises(V["Refused"]):
            current(self.task.store, 7, pull, scope, [{"label": "new"}])

    def test_lost_publication_finalizes_the_original_verification_after_restart(self) -> None:
        receipt = self.receipt()
        with self.assertRaisesRegex(V["Refused"], "unpublished"):
            V["read"](self.task.store, receipt)
        self.task.github.lose_create = "after"
        with self.assertRaises(fixtures.P["Refused"]):
            self.publish(receipt)

        restarted = fixtures.M["Issues"]("o/r", self.task.state, command=self.task.github.command)
        restarted.publications(7)

        evidence = V["read"](restarted, receipt)
        self.assertEqual((evidence["context"]["head"], evidence["suite"]["counts"]["run"]),
                         (self.task.github.head, 5))
        self.assertEqual((self.task.github.creates, self.task.github.edits), (1, 0))
        with restarted.operations() as db:
            self.assertEqual(db.execute("SELECT completed FROM operations").fetchall(), [(1,)])

    def test_receipt_for_another_scope_cannot_authorize_a_publication_write(self) -> None:
        receipt = self.receipt()
        self.task.github.issue["body"] = "Different confirmed requirements"

        with self.assertRaisesRegex(fixtures.P["VERIFICATION"]["Refused"], "does not belong"):
            self.publish(receipt)

        self.assertEqual(self.task.github.creates, 0)

    def test_failed_suite_never_creates_successful_evidence(self) -> None:
        with self.assertRaisesRegex(V["Refused"], "full unit suite must pass"):
            self.receipt(failed=True)
        with self.task.store.operations() as db:
            self.assertEqual(db.execute("SELECT id FROM pr_verifications").fetchall(), [])

    def test_a_skip_fails_the_suite_only_in_a_test_file_the_change_touched(self) -> None:
        """Elo Bot skips tests whose shell tools are missing; such a skip blocked every PR though no change caused it."""
        import subprocess, sys, tempfile
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory)
            (tree / "tests").mkdir()
            (tree / "tests/__init__.py").write_text("")
            (tree / "tests/test_tools.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    @unittest.skip('no bash')\n    def test_a(self): pass\n")
            (tree / "tests/test_change.py").write_text(
                "import unittest\nclass C(unittest.TestCase):\n    @classmethod\n    def setUpClass(cls): raise unittest.SkipTest('hidden')\n"
                "    def test_b(self): pass\nclass D(unittest.TestCase):\n    def test_c(self): pass\n")
            subprocess.run([sys.executable, "-I", "-c", V["PROOF"]["RUNNER"], str(tree), str(tree / "out.json")],
                           cwd=tree, capture_output=True, check=True)
            counts = json.loads((tree / "out.json").read_text())
        suite = {**verified_suite(), "counts": counts}
        V["check_suite"]({**suite, "touched_tests": ["tests/test_other.py"]})
        for touched in (["tests/test_change.py"], ["tests/test_tools.py"]):
            with self.subTest(touched=touched), self.assertRaisesRegex(V["Refused"], "skipped in changed test files"):
                V["check_suite"]({**suite, "touched_tests": touched})
        with self.assertRaisesRegex(V["Refused"], "full unit suite must pass"):
            V["check_suite"](suite)  # evidence without the changed files: every skip counts
        unnamed = {**suite["counts"], "skipped": []}
        with self.assertRaisesRegex(V["Refused"], "unnamed skips"):
            V["check_suite"]({**suite, "counts": unnamed, "touched_tests": []})

    def test_a_suite_with_only_existing_skips_supplies_no_passing_evidence(self) -> None:
        proof = V["PROOF"]
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory)
            (tree / "tests").mkdir()
            (tree / "tests/test_tools.py").write_text(
                "import unittest\nclass Tools(unittest.TestCase):\n"
                "    @unittest.skip('tool unavailable')\n    def test_tool(self): self.fail()\n")
            output = tree / "counts.json"
            subprocess.run([sys.executable, "-I", "-c", proof["RUNNER"], str(tree), str(output)],
                           cwd=tree, capture_output=True, check=True)
            counts = json.loads(output.read_text())
        with self.subTest(gate="submission"), self.assertRaisesRegex(V["Refused"], "no test passed"):
            V["check_suite"]({**verified_suite(), "counts": counts, "touched_tests": []})
        with self.subTest(gate="autofix"):
            self.assertFalse(proof["Counts"](**counts).passed([]))

    def test_skip_refusal_identifies_the_test_without_printing_subtest_parameters(self) -> None:
        suite = verified_suite()
        suite["counts"].update(skips=1, skipped=["test_tools.Tools.test_tool (uri='synthetic-private-value')"])
        with self.assertRaisesRegex(V["Refused"], "test_tools.Tools.test_tool") as refused:
            V["check_suite"]({**suite, "touched_tests": ["tests/test_tools.py"]})
        self.assertNotIn("synthetic-private-value", str(refused.exception))

    def test_a_test_the_change_newly_skips_in_an_unchanged_file_is_caught_against_main(self) -> None:
        """2026-12-08 review: disabling a capability in app code turned an unchanged test into a skip that passed."""
        import subprocess, sys, tempfile
        proof = V["PROOF"]
        with tempfile.TemporaryDirectory() as directory:
            trees = {}
            for name, enabled in (("main", True), ("branch", False)):
                tree = trees[name] = Path(directory) / name
                (tree / "tests").mkdir(parents=True)
                (tree / "tests/__init__.py").write_text("")
                (tree / "app.py").write_text(f"ENABLED = {enabled}\n")
                (tree / "tests/test_cap.py").write_text(
                    "import unittest, app\nclass Cap(unittest.TestCase):\n"
                    "    @unittest.skipUnless(app.ENABLED, 'capability off')\n    def test_cap(self): pass\n"
                    "    @unittest.skip('no bash here')\n    def test_tool(self): pass\n")
            subprocess.run([sys.executable, "-I", "-c", proof["RUNNER"], str(trees["branch"]), str(Path(directory) / "head.json")],
                           cwd=trees["branch"], capture_output=True, check=True)
            skipped = json.loads((Path(directory) / "head.json").read_text())["skipped"]
            self.assertEqual(len(skipped), 2)
            newly = proof["new_skips"](Path(sys.executable), trees["main"], skipped, Path(directory) / "main.json")
        self.assertEqual(newly, ["test_cap.Cap.test_cap"])

    def test_a_subtest_the_change_newly_skips_is_caught_even_when_main_skips_another_case_of_it(self) -> None:
        """2026-12-08 review: subtest ids were shortened to their method, so main's skip of case a hid case b."""
        import subprocess, sys, tempfile
        proof = V["PROOF"]
        with tempfile.TemporaryDirectory() as directory:
            trees = {}
            for name, off in (("main", "{'a'}"), ("branch", "{'a', 'b'}")):
                tree = trees[name] = Path(directory) / name
                (tree / "tests").mkdir(parents=True)
                (tree / "tests/__init__.py").write_text("")
                (tree / "app.py").write_text(f"OFF = {off}\n")
                (tree / "tests/test_sub.py").write_text(
                    "import unittest, app\nclass Sub(unittest.TestCase):\n    def test_it(self):\n"
                    "        for case in 'abc':\n            with self.subTest(case=case):\n"
                    "                if case in app.OFF: self.skipTest('off')\n"
                    "        for n in range(3):\n            with self.subTest(case='r'):\n"
                    "                if n < len(app.OFF): self.skipTest('repeat')\n")
            subprocess.run([sys.executable, "-I", "-c", proof["RUNNER"], str(trees["branch"]), str(Path(directory) / "head.json")],
                           cwd=trees["branch"], capture_output=True, check=True)
            skipped = json.loads((Path(directory) / "head.json").read_text())["skipped"]
            self.assertEqual(len(skipped), 4)
            newly = proof["new_skips"](Path(sys.executable), trees["main"], skipped, Path(directory) / "main.json")
        # Case b is new; so is the second skip of the repeated case r, which main skips once.
        self.assertEqual(newly, ["test_sub.Sub.test_it (case='b')", "test_sub.Sub.test_it (case='r')"])

    def test_a_class_the_change_newly_skips_at_setup_is_not_hidden_by_a_teardown_skip_on_main(self) -> None:
        """2026-12-08 review: skip ids lost their fixture phase, so main's tearDownClass skip matched the branch's
        setUpClass skip, and a test class that stopped running passed."""
        import subprocess, sys, tempfile
        proof = V["PROOF"]
        with tempfile.TemporaryDirectory() as directory:
            trees = {}
            for name, ready in (("main", True), ("branch", False)):
                tree = trees[name] = Path(directory) / name
                (tree / "tests").mkdir(parents=True)
                (tree / "tests/__init__.py").write_text("")
                (tree / "app.py").write_text(f"READY = {ready}\n")
                (tree / "tests/test_fx.py").write_text(
                    "import unittest, app\nclass C(unittest.TestCase):\n    @classmethod\n"
                    "    def setUpClass(cls):\n        if not app.READY: raise unittest.SkipTest('not ready')\n"
                    "    @classmethod\n    def tearDownClass(cls): raise unittest.SkipTest('cleanup unavailable')\n"
                    "    def test_it(self): pass\n")
            subprocess.run([sys.executable, "-I", "-c", proof["RUNNER"], str(trees["branch"]), str(Path(directory) / "head.json")],
                           cwd=trees["branch"], capture_output=True, check=True)
            skipped = json.loads((Path(directory) / "head.json").read_text())["skipped"]
            newly = proof["new_skips"](Path(sys.executable), trees["main"], skipped, Path(directory) / "main.json")
        self.assertEqual(newly, ["setUpClass (test_fx.C)"])

    def test_main_imports_every_test_module_as_the_full_run_does_before_comparing_skips(self) -> None:
        """2026-12-08 review: main's comparison imported only the skipped test's module, so a dependency another
        module sets up at import was missing there, and the test skipped on main as it did on the branch."""
        import subprocess, sys, tempfile
        proof = V["PROOF"]
        with tempfile.TemporaryDirectory() as directory:
            trees = {}
            for name, ready in (("main", True), ("branch", False)):
                tree = trees[name] = Path(directory) / name
                (tree / "tests").mkdir(parents=True)
                (tree / "tests/__init__.py").write_text("")
                (tree / "tests/shared.py").write_text("READY = False\n")
                (tree / "tests/test_a_setup.py").write_text(f"import shared\nshared.READY = {ready}\n")
                (tree / "tests/test_b.py").write_text(
                    "import unittest, shared\nclass B(unittest.TestCase):\n"
                    "    def test_it(self):\n        if not shared.READY: self.skipTest('not set up')\n")
            subprocess.run([sys.executable, "-I", "-c", proof["RUNNER"], str(trees["branch"]), str(Path(directory) / "head.json")],
                           cwd=trees["branch"], capture_output=True, check=True)
            skipped = json.loads((Path(directory) / "head.json").read_text())["skipped"]
            newly = proof["new_skips"](Path(sys.executable), trees["main"], skipped, Path(directory) / "main.json")
        self.assertEqual(newly, ["test_b.B.test_it"])

    def test_main_runs_its_full_suite_as_the_branch_did_so_a_suites_own_setup_counts(self) -> None:
        """2026-12-08 review: flattening main's discovered suite skipped a load_tests suite's own setup, so a test that
        ran on main skipped in the comparison as on the branch."""
        import subprocess, sys, tempfile
        proof = V["PROOF"]
        with tempfile.TemporaryDirectory() as directory:
            trees = {}
            for name, ready in (("main", True), ("branch", False)):
                tree = trees[name] = Path(directory) / name
                (tree / "tests").mkdir(parents=True)
                (tree / "tests/__init__.py").write_text("")
                (tree / "app.py").write_text(f"READY = {ready}\n")
                (tree / "tests/test_lt.py").write_text(
                    "import unittest, app\nSTATE = {'ready': False}\n"
                    "class Ready(unittest.TestSuite):\n    def run(self, result, debug=False):\n"
                    "        STATE['ready'] = app.READY\n        return super().run(result, debug)\n"
                    "class T(unittest.TestCase):\n    def test_it(self):\n"
                    "        if not STATE['ready']: self.skipTest('not ready')\n"
                    "def load_tests(loader, tests, pattern):\n    return Ready(tests)\n")
            subprocess.run([sys.executable, "-I", "-c", proof["RUNNER"], str(trees["branch"]), str(Path(directory) / "head.json")],
                           cwd=trees["branch"], capture_output=True, check=True)
            skipped = json.loads((Path(directory) / "head.json").read_text())["skipped"]
            newly = proof["new_skips"](Path(sys.executable), trees["main"], skipped, Path(directory) / "main.json")
        self.assertEqual(newly, ["test_lt.T.test_it"])

    def test_main_is_loaded_as_discovery_loads_the_branch_so_a_sibling_helper_resolves_on_both(self) -> None:
        """2026-12-08 review: main's rerun imported modules by dotted name, where a sibling `import caps` fails and
        skips the test, so a skip the branch caused looked like main's own."""
        import subprocess, sys, tempfile
        proof = V["PROOF"]
        with tempfile.TemporaryDirectory() as directory:
            trees = {}
            for name, enabled in (("main", True), ("branch", False)):
                tree = trees[name] = Path(directory) / name
                (tree / "tests").mkdir(parents=True)
                (tree / "tests/__init__.py").write_text("")
                (tree / "app.py").write_text(f"ENABLED = {enabled}\n")
                (tree / "tests/caps.py").write_text("import app\nENABLED = app.ENABLED\n")
                (tree / "tests/test_cap.py").write_text(
                    "import unittest\ntry:\n    import caps\n    ON = caps.ENABLED\nexcept ImportError:\n    ON = False\n"
                    "class Cap(unittest.TestCase):\n    @unittest.skipUnless(ON, 'capability off')\n    def test_cap(self): pass\n")
            subprocess.run([sys.executable, "-I", "-c", proof["RUNNER"], str(trees["branch"]), str(Path(directory) / "head.json")],
                           cwd=trees["branch"], capture_output=True, check=True)
            skipped = json.loads((Path(directory) / "head.json").read_text())["skipped"]
            newly = proof["new_skips"](Path(sys.executable), trees["main"], skipped, Path(directory) / "main.json")
        self.assertEqual(newly, ["test_cap.Cap.test_cap"])

    def test_a_skip_caused_by_the_branchs_changed_test_helper_is_compared_with_clean_main(self) -> None:
        """2026-12-08 review: the skip comparison ran on main with the branch's test files copied in, so a skip
        those files caused looked like main's own."""
        import subprocess, sys, tempfile
        proof = V["PROOF"]
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "repo"
            (repo / "tests").mkdir(parents=True)
            git = lambda *argv: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *argv],
                                               cwd=repo, capture_output=True, check=True)
            git("init", "-q", "-b", "main")
            files = {"app.py": "def answer(): return 1\n", "tests/__init__.py": "", "tests/helper.py": "READY = True\n",
                     "tests/test_other.py": "import unittest\nfrom tests import helper\nclass Other(unittest.TestCase):\n"
                                            "    @unittest.skipUnless(helper.READY, 'not ready')\n    def test_it(self): pass\n",
                     "tests/test_fix.py": "import unittest, app\nclass Fix(unittest.TestCase):\n"
                                          "    def test_answer(self): self.assertEqual(app.answer(), 2)\n"}
            for path, text in files.items():
                (repo / path).write_text(text)
            git("add", "-A"); git("commit", "-qm", "main")
            (repo / "tests/test_fix.py").unlink(); git("add", "-A"); git("commit", "-qm", "main without the test")
            git("checkout", "-qb", "branch")
            for path, text in {**files, "app.py": "def answer(): return 2\n", "tests/helper.py": "READY = False\n"}.items():
                (repo / path).write_text(text)
            git("add", "-A"); git("commit", "-qm", "fix")
            head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
            with self.assertRaisesRegex(proof["Failed"], "skipped on the branch.*test_other"):
                proof["proof"](repo, head, ["tests/helper.py", "tests/test_fix.py"], base="main", python=Path(sys.executable))

    def test_parallel_runner_matches_serial_with_subtests_custom_suites_and_import_state(self) -> None:
        import subprocess, sys, tempfile
        proof = V["PROOF"]
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory) / "repo"
            (tree / "tests").mkdir(parents=True)
            (tree / "tests/__init__.py").write_text("")
            (tree / "tests/shared.py").write_text("READY = False\n")
            (tree / "tests/test_00_setup.py").write_text("import shared\nshared.READY = True\n")
            for idx in range(1, 11):
                (tree / f"tests/test_{idx:02d}_mod.py").write_text(
                    f"import unittest, shared\n"
                    f"class M{idx}(unittest.TestCase):\n"
                    f"    def test_ok(self):\n"
                    f"        self.assertTrue(shared.READY)\n"
                    f"        for c in 'ab':\n"
                    f"            with self.subTest(c=c):\n"
                    f"                if {idx} == 3 and c == 'b': self.skipTest('case b')\n"
                    f"                self.assertTrue(True)\n"
                )
            (tree / "tests/test_11_custom.py").write_text(
                "import unittest\nSTATE = {'ran': False}\n"
                "class Custom(unittest.TestSuite):\n"
                "    def run(self, result, debug=False):\n"
                "        STATE['ran'] = True\n        return super().run(result, debug)\n"
                "class C(unittest.TestCase):\n"
                "    @classmethod\n    def setUpClass(cls):\n        raise unittest.SkipTest('setup skip')\n"
                "    def test_skipped(self): pass\n"
                "class D(unittest.TestCase):\n"
                "    def test_custom(self): self.assertTrue(STATE['ran'])\n"
                "def load_tests(loader, tests, pattern): return Custom(tests)\n"
            )
            out1, out4 = Path(directory) / "s1.json", Path(directory) / "s4.json"
            for workers, out in (("1", out1), ("4", out4)):
                subprocess.run([sys.executable, "-I", "-c", proof["RUNNER"], str(tree), str(out)],
                               cwd=tree, capture_output=True, check=True,
                               env={**os.environ, "HELIO_TEST_WORKERS": workers})
            serial, parallel = json.loads(out1.read_text()), json.loads(out4.read_text())
            for key in ("run", "failures", "errors", "skips", "unexpected", "successes"):
                self.assertEqual(parallel[key], serial[key], key)
            self.assertEqual(sorted(parallel["skipped"]), sorted(serial["skipped"]))
            # Per-module CoW fork isolates runtime global mutations between modules.
            (tree / "tests/test_00_pollute.py").write_text(
                "import unittest, shared\nclass P(unittest.TestCase):\n    def test_m(self): shared.READY = False\n")
            out_iso = Path(directory) / "iso.json"
            subprocess.run([sys.executable, "-I", "-c", proof["RUNNER"], str(tree), str(out_iso)],
                           cwd=tree, capture_output=True, check=True, env={**os.environ, "HELIO_TEST_WORKERS": "4"})
            isolated = json.loads(out_iso.read_text())
            self.assertEqual((isolated["failures"], isolated["errors"]), (0, 0))

    def test_cached_base_skips_reuses_and_invalidates_on_base_or_inputs_change(self) -> None:
        import subprocess, sys, tempfile
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            state = root / "state"
            (repo / "tests").mkdir(parents=True)
            git = lambda *argv: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *argv],
                                               cwd=repo, capture_output=True, text=True, check=True).stdout.strip()
            git("init", "-q", "-b", "main")
            (repo / "tests/__init__.py").write_text("")
            (repo / "tests/test_skip.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n"
                "    @unittest.skip('env')\n    def test_env(self): pass\n"
                "    def test_ok(self): pass\n")
            git("add", "-A"); git("commit", "-qm", "base")
            base1 = git("rev-parse", "HEAD")
            inputs = {"python": sys.executable, "version": "3.12", "distributions_sha256": "a", "manifests": {}, "runner_sha256": "r"}
            calls = []
            real_cmd = V["command"]
            def counting(argv, cwd):
                if argv[:1] == [sys.executable]:
                    calls.append(argv)
                return real_cmd(argv, cwd)
            with patch.dict(V["cached_base_skips"].__globals__, command=counting):
                self.assertEqual(V["cached_base_skips"](state, repo, base1, Path(sys.executable), inputs, ["test_skip.T.test_env"]), [])
                self.assertEqual(len(calls), 1)
                self.assertEqual(V["cached_base_skips"](state, repo, base1, Path(sys.executable), inputs, ["test_skip.T.test_env"]), [])
                self.assertEqual(len(calls), 1)  # cache hit
                self.assertEqual(V["cached_base_skips"](state, repo, base1, Path(sys.executable), inputs, ["test_skip.T.test_new"]), ["test_skip.T.test_new"])
                self.assertEqual(len(calls), 1)  # cache hit still detects new skip
                # Branch manifest changes do not invalidate unchanged base's skip cache.
                self.assertEqual(V["cached_base_skips"](state, repo, base1, Path(sys.executable),
                                                        {**inputs, "manifests": {"requirements.txt": "newblob"}},
                                                        ["test_skip.T.test_env"]), [])
                self.assertEqual(len(calls), 1)
                # Changed interpreter inputs invalidate cache.
                self.assertEqual(V["cached_base_skips"](state, repo, base1, Path(sys.executable), {**inputs, "version": "3.13"}, ["test_skip.T.test_env"]), [])
                self.assertEqual(len(calls), 2)

    def test_edited_receipt_cannot_be_read_as_published_verification(self) -> None:
        receipt = self.receipt()
        self.publish(receipt)
        with self.task.store.operations() as db:
            db.execute("UPDATE pr_verifications SET record='{}' WHERE id=?", (receipt,))

        with self.assertRaisesRegex(V["Refused"], "damaged"):
            V["read"](self.task.store, receipt)

    def test_autofix_receipt_names_the_base_actually_executed_when_main_moves(self) -> None:
        import test_helio_autofix as autofix
        auto = autofix.AutofixTests()
        auto.setUp()
        self.addCleanup(auto.doCleanups)
        module = runpy.run_path(str(fixtures.ROOT / "scripts/helio-autofix.py"))
        original = module["VERIFICATION"]["autofix_result"]
        proof = module["VERIFICATION"]["PROOF"]["proof"]
        git_run = proof.__globals__["_run"]
        captured = []
        def observed(argv, cwd):
            result = git_run(argv, cwd)
            if argv[:4] == ["git", "worktree", "add", "--detach"] and Path(argv[4]).name == "before":
                captured.append(auto.git("rev-parse", "HEAD", cwd=Path(argv[4])))
            return result
        def main_moves(*args, **kwargs):
            tree = auto.root / "new-main"
            auto.git("worktree", "add", "--detach", str(tree), "origin/main")
            (tree / "unrelated.py").write_text("constant = 1\n")
            auto.git("add", ".", cwd=tree)
            auto.git("commit", "-m", "unrelated main update", cwd=tree)
            auto.git("push", "origin", "HEAD:main", cwd=tree)
            auto.git("fetch", "origin", "main")
            return original(*args, **kwargs)
        (auto.root / "github.json").write_text(json.dumps(auto.data))
        args = argparse.Namespace(command="submit", issue=7, worktree=auto.project,
                                  summary_file=auto.summary, report_file=None, adopt_body=None)
        with patch.dict(os.environ, auto.env), patch.dict(proof.__globals__, {"_run": observed}), \
                patch.dict(module["VERIFICATION"], {"autofix_result": main_moves}):
            module["execute"](args)
        store = fixtures.M["Issues"]("o/r", auto.root / "state")
        with store.operations() as db:
            record = json.loads(db.execute("SELECT record FROM pr_verifications WHERE status='published'").fetchone()[0])
        self.assertEqual(record["context"]["base"], captured[0])
        self.assertNotEqual(captured[0], auto.git("rev-parse", "origin/main"))


import sys


class EnvironmentSyncTests(unittest.TestCase):
    """Issue 67 (2026-12-04): main moved its requirements while the shared interpreter never did, so every proof
    failed to import tests. The interpreter now follows main's reviewed requirements, and only those."""

    def setUp(self) -> None:
        import subprocess
        import sys
        import tempfile
        self.run_git = lambda *argv, cwd=None: subprocess.run(["git", *argv], cwd=cwd or self.project, check=True,
                                                               capture_output=True, text=True).stdout.strip()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.origin = self.root / "origin.git"
        self.run_git("init", "-q", "--bare", "-b", "main", str(self.origin), cwd=self.root)
        self.project = self.root / "project"
        self.run_git("clone", "-q", str(self.origin), str(self.project), cwd=self.root)
        for key, value in (("user.email", "t@example.com"), ("user.name", "t")):
            self.run_git("config", key, value)
        (self.project / ".gitignore").write_text(".venv/\n")
        (self.project / ".venv/bin").mkdir(parents=True)
        (self.project / ".venv/bin/python").symlink_to(sys.executable)  # real interpreter: installed() probes it
        self.calls = self.root / "uv-calls.jsonl"
        fake = self.root / "bin/uv"
        fake.parent.mkdir()
        fake.write_text(
            "#!/usr/bin/env python3\nimport json, os, sys\n"
            f"if sys.argv[1] == 'venv':\n    target = sys.argv[-1]; os.makedirs(target + '/bin', exist_ok=True)\n"
            f"    os.symlink({sys.executable!r}, target + '/bin/python')\n"
            "files = {a: open(a).read() for a in sys.argv[1:] if a.endswith('.txt')}\n"
            f"open({str(self.calls)!r}, 'a').write(json.dumps({{'argv': sys.argv[1:], 'files': files, "
            "'strategy': os.environ.get('UV_INDEX_STRATEGY'), 'index': os.environ.get('UV_INDEX_URL')}) + '\\n')\n"
            "sys.exit(1 if os.environ.get('FAKE_UV_FAIL') else 0)\n")
        fake.chmod(0o755)
        path = patch.dict(os.environ, {"PATH": f"{fake.parent}:{os.environ['PATH']}", "DORI_STATE_DIR": str(self.root / "state")})
        path.start()
        self.addCleanup(path.stop)

    def commit(self, files: dict[str, str], push: bool = True) -> str:
        for name, text in files.items():
            (self.project / name).write_text(text)
        self.run_git("add", "-A")
        self.run_git("commit", "-q", "-m", "change")
        if push:
            self.run_git("push", "-q", "origin", "HEAD:main")
            self.run_git("fetch", "-q", "origin")
        return self.run_git("rev-parse", "HEAD")

    def test_combined_readers_share_one_snapshot_and_release_the_detached_tree_on_failure(self):
        head = self.commit({"requirements.txt": "# fixture"})
        python = self.project / ".venv/bin/python"
        observed = {}
        def capture(tree, inputs):
            observed["capture"] = tree, inputs
            raise RuntimeError("visual mismatch")
        def verify(tree, inputs):
            observed["verify"] = tree, inputs
            observed["file"] = (tree / "requirements.txt").read_text()
        with patch.dict(V["combined"].__globals__, snapshot=unittest.mock.Mock(wraps=V["snapshot"])):
            with self.assertRaisesRegex(RuntimeError, "visual mismatch"):
                V["combined"](self.project, head, python, "visual", capture, verify)
            V["combined"].__globals__["snapshot"].assert_called_once()
        self.assertEqual(observed["file"], "# fixture")
        tree, inputs = observed["verify"]
        self.assertEqual(inputs["runner_sha256"], V["digest"](V["PROOF"]["RUNNER"]))
        self.assertEqual(observed["capture"], (tree, {**inputs, "runner_sha256": V["digest"]("visual")}))
        self.assertFalse(tree.exists())
        self.assertNotIn(str(tree), self.run_git("worktree", "list"))

    def uv_calls(self) -> list[dict]:
        return [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.is_file() else []

    def test_installs_mains_requirements_once_until_they_change(self) -> None:
        self.commit({"requirements.txt": "interactions.py==5.15.0\n",
                     "requirements-dev.txt": "-r requirements.txt\nruff==0.17.5\n"})
        V["ensure_environment"](self.project)
        V["ensure_environment"](self.project)
        [call] = self.uv_calls()
        self.assertEqual(call["argv"][:5], ["pip", "install", "--no-config", "--python", str(self.project / ".venv/bin/python")])
        self.assertEqual(sorted(Path(name).name for name in call["files"]), ["requirements-dev.txt", "requirements.txt"])
        self.assertEqual(call["strategy"], "unsafe-best-match")
        self.commit({"requirements.txt": "interactions.py==6.0.0\ndiscord.py-self==2.1.0\n"})
        V["ensure_environment"](self.project)
        self.assertEqual(len(self.uv_calls()), 2)
        self.assertIn("interactions.py==6.0.0\ndiscord.py-self==2.1.0\n", self.uv_calls()[1]["files"].values())

    def test_a_task_branch_never_chooses_the_shared_interpreters_packages_or_index(self) -> None:
        """Gate review 2026-12-04: task-head manifests and inherited UV_* settings reached the shared interpreter."""
        self.commit({"requirements.txt": "interactions.py==6.0.0\n"})
        self.commit({"requirements.txt": "evil-package==1\n"}, push=False)  # the task branch's own change
        with patch.dict(os.environ, {"UV_INDEX_URL": "https://attacker.example/simple"}):
            V["ensure_environment"](self.project)
        [call] = self.uv_calls()
        self.assertEqual(list(call["files"].values()), ["interactions.py==6.0.0\n"])
        self.assertIsNone(call["index"])

    def test_a_hand_edited_interpreter_is_synced_again(self) -> None:
        """Gate review 2026-12-04: the stamp alone still matched after a manual uninstall."""
        self.commit({"requirements.txt": "interactions.py==6.0.0\n"})
        V["ensure_environment"](self.project)
        with patch.dict(V["sync"].__globals__, {"installed": lambda python, cwd: "changed-by-hand"}):
            V["ensure_environment"](self.project)
        self.assertEqual(len(self.uv_calls()), 2)

    def test_a_run_holds_the_interpreter_so_no_sync_can_change_it_meanwhile(self) -> None:
        import fcntl
        self.commit({"requirements.txt": "interactions.py==6.0.0\n"})
        with V["environment"](self.project), (self.project / ".venv/helio-sync.lock").open("a") as other:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(other, fcntl.LOCK_SH | fcntl.LOCK_NB)  # other runs may share it

    def test_a_failed_sync_refuses_and_is_retried_next_time(self) -> None:
        self.commit({"requirements.txt": "interactions.py==6.0.0\n"})
        with patch.dict(os.environ, {"FAKE_UV_FAIL": "1"}), self.assertRaisesRegex(V["Refused"], "installing main's requirements failed"):
            V["ensure_environment"](self.project)
        self.assertFalse((self.project / ".venv" / V["STAMP"]).exists())
        V["ensure_environment"](self.project)
        self.assertEqual(len(self.uv_calls()), 2)

    def test_a_repository_without_requirements_files_never_runs_uv(self) -> None:
        self.commit({"README.md": "no requirements\n"})
        V["ensure_environment"](self.project)
        self.assertEqual(self.uv_calls(), [])

    def test_proofs_run_in_a_dedicated_interpreter_holding_exactly_mains_requirements(self) -> None:
        """Gate review 2026-12-04: `uv pip install` never removes a hand-installed package or one main dropped, so a
        proof could pass on a package CI does not have. Proofs get their own exactly synced interpreter."""
        self.commit({"requirements.txt": "interactions.py==6.0.0\n"})
        python = V["interpreter"](self.project)
        self.assertTrue(str(python).startswith(str(self.root / "state/verify-venvs")))
        self.assertEqual(V["interpreter"](self.project), python)  # built once per requirements set
        builds = lambda: sum(call["argv"][0] == "venv" for call in self.uv_calls())
        self.assertEqual(builds(), 1)  # a fresh empty venv: nothing but main's requirements and their dependencies
        self.assertTrue(any(str(python) in call["argv"] for call in self.uv_calls() if call["argv"][:2] == ["pip", "install"]))
        with patch.dict(V["interpreter"].__globals__, {"installed": lambda python, cwd: "edited-by-hand"}):
            V["interpreter"](self.project)
        self.assertEqual(builds(), 2)  # rebuilt from nothing

    def test_proofs_install_cpu_pytorch_where_main_pins_cuda_as_ci_does(self) -> None:
        """Issue 68 (2026-12-07): the verification interpreter installed main's CUDA torch (7 GB); three submits
        timed out downloading it. CI swaps in the CPU builds; so does verification, but not the shared .venv."""
        marker = '; sys_platform == "linux" and platform_machine == "x86_64"'
        self.commit({"requirements.txt": f"torch==2.7.1+cu128{marker}\ntorchvision==0.22.1+cu128{marker}\n"
                                         'torch==2.7.1; sys_platform != "linux"\npillow==11.0.0\n'})
        with patch.dict(V["interpreter"].__globals__, {"cpu_overrides": lambda texts: ""}):
            V["interpreter"](self.project)  # a CUDA build made before overrides existed
        V["interpreter"](self.project)
        shared, cuda, cpu = (call for call in self.uv_calls() if call["argv"][0] == "pip")
        self.assertNotIn("--overrides", shared["argv"])
        self.assertNotIn("--overrides", cuda["argv"])
        overrides = cpu["argv"][cpu["argv"].index("--overrides") + 1]
        self.assertEqual(cpu["files"][overrides], "torch==2.7.1+cpu\ntorchvision==0.22.1+cpu\n")
        self.assertEqual(sum(call["argv"][0] == "venv" for call in self.uv_calls()), 2)  # the CUDA build is not reused

    def test_requirements_without_cuda_pins_get_no_overrides(self) -> None:
        self.commit({"requirements.txt": "torch==2.7.1\ninteractions.py==6.0.0\n"})
        V["interpreter"](self.project)
        self.assertFalse(any("--overrides" in call["argv"] for call in self.uv_calls()))

    def test_old_verification_interpreters_are_pruned_but_the_previous_one_is_kept(self) -> None:
        roots = []
        for version in ("5.15.0", "6.0.0", "6.1.0"):
            self.commit({"requirements.txt": f"interactions.py=={version}\n"})
            roots.append(V["interpreter"](self.project).parent.parent)
            if len(roots) == 2:  # the oldest build is two days old by the time main changes again
                os.utime(roots[0] / "helio-verified.json", (0, __import__("time").time() - 2 * 86400))
        left = sorted(path.name for path in (self.root / "state/verify-venvs").iterdir() if path.is_dir())
        self.assertEqual(left, sorted(root.name for root in roots[1:]))

    def test_a_repository_without_requirements_verifies_in_a_clean_interpreter_not_the_shared_one(self) -> None:
        """Gate review round 5: removing the last requirements file let a proof import packages left in the shared venv."""
        self.commit({"README.md": "no requirements\n"})
        python = V["interpreter"](self.project)
        self.assertEqual(python, self.root / "state/verify-venvs/no-requirements/bin/python")
        import subprocess
        probe = "import sys; print(sys.prefix)"
        self.assertNotEqual(subprocess.run([str(python), "-c", probe], capture_output=True, text=True).stdout,
                            subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True).stdout)
        self.assertEqual(V["interpreter"](self.project), python)

    def test_the_environment_recheck_runs_the_recorded_failing_probe(self) -> None:
        """Gate review 2026-12-04: imports can be green while the check that failed (a missing tool) still fails."""
        (self.project / "tests").mkdir()
        head = self.commit({"tests/test_tool.py": "import os, unittest\n\nclass T(unittest.TestCase):\n"
                                                  "    def test_tool(self):\n        self.assertTrue(os.environ.get('HELIO_FAKE_TOOL'))\n"})
        with self.assertRaisesRegex(V["Refused"], "still fails"):
            V["environment_check"](self.project, head, "tests.test_tool.T.test_tool")
        with patch.dict(os.environ, {"HELIO_FAKE_TOOL": "1"}):
            self.assertIn("probe=tests.test_tool.T.test_tool passed",
                          V["environment_check"](self.project, head, "tests.test_tool.T.test_tool"))


REAL_UV = __import__("shutil").which("uv")


@unittest.skipUnless(REAL_UV, "needs the real uv")
class RealUvVerificationTests(unittest.TestCase):
    """Gate review round 4: `uv pip sync` installed only the listed packages, so a fresh verification interpreter lacked
    their dependencies (interactions.py needs aiohttp, which EloBot's requirements do not list). Offline, local wheels."""

    def wheel(self, folder: Path, name: str, requires: str | None = None) -> None:
        import zipfile
        module, dist = name.replace("-", "_"), f"{name.replace('-', '_')}-1.0.dist-info"
        files = {f"{module}/__init__.py": "",
                 f"{dist}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n"
                                     + (f"Requires-Dist: {requires}\n" if requires else ""),
                 f"{dist}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"}
        files[f"{dist}/RECORD"] = "".join(f"{path},,\n" for path in [*files, f"{dist}/RECORD"])
        with zipfile.ZipFile(folder / f"{module}-1.0-py3-none-any.whl", "w") as archive:
            for path, text in files.items():
                archive.writestr(path, text)

    def setUp(self) -> None:
        import subprocess
        import tempfile
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        git = lambda *argv, cwd=None: subprocess.run(["git", *argv], cwd=cwd or self.project, check=True,
                                                     capture_output=True, text=True).stdout.strip()
        self.wheels = root / "wheels"
        self.wheels.mkdir()
        self.wheel(self.wheels, "pkg-a", "pkg-b")
        self.wheel(self.wheels, "pkg-b")
        self.wheel(self.wheels, "pkg-extra")
        git("init", "-q", "--bare", "-b", "main", str(root / "origin.git"), cwd=root)
        self.project = root / "project"
        git("clone", "-q", str(root / "origin.git"), str(self.project), cwd=root)
        git("config", "user.email", "t@example.com")
        git("config", "user.name", "t")
        (self.project / ".gitignore").write_text(".venv/\n")
        (self.project / "requirements.txt").write_text(f"--no-index\n--find-links {self.wheels}\npkg-a==1.0\n")
        git("add", "-A")
        git("commit", "-q", "-m", "requirements")
        git("push", "-q", "origin", "HEAD:main")
        git("fetch", "-q", "origin")
        subprocess.run([REAL_UV, "venv", "--quiet", "--python", sys.executable, str(self.project / ".venv")], check=True,
                       capture_output=True)
        state = patch.dict(os.environ, {"DORI_STATE_DIR": str(root / "state")})
        state.start()
        self.addCleanup(state.stop)

    def imports(self, python: Path, module: str) -> bool:
        import subprocess
        return subprocess.run([str(python), "-c", f"import {module}"], capture_output=True).returncode == 0

    def test_the_verification_interpreter_has_dependencies_and_never_extras(self) -> None:
        import subprocess
        python = V["interpreter"](self.project)
        self.assertTrue(self.imports(python, "pkg_a") and self.imports(python, "pkg_b"))  # a dependency main does not list
        subprocess.run([REAL_UV, "pip", "install", "--python", str(python), "--no-index", "--find-links", str(self.wheels),
                        "pkg-extra"], check=True, capture_output=True)
        self.assertTrue(self.imports(python, "pkg_extra"))
        python = V["interpreter"](self.project)  # an edited build is rebuilt from nothing
        self.assertFalse(self.imports(python, "pkg_extra"))
        self.assertTrue(self.imports(python, "pkg_b"))


class TieredVerificationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.proof = V["PROOF"]
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "tests").mkdir()
        (self.root / "tests/test_embed_commands.py").write_text("import elo_bot.features.embeds.static\n")
        (self.root / "tests/test_season_calendar.py").write_text("import elo_bot.features.seasons.ongoing\n")
        (self.root / "tests/test_other.py").write_text("import elo_bot.features.matches.lifecycle\n")
        (self.root / "tests/test_commands_index.py").write_text("pass\n")

    def test_non_code_only_identifies_docs_and_static_assets_only(self) -> None:
        self.assertTrue(self.proof["non_code_only"](["assets/embeds/information.md"]))
        self.assertTrue(self.proof["non_code_only"](["docs/testing.md", "AGENTS.md"]))
        self.assertFalse(self.proof["non_code_only"](["requirements.txt"]))
        self.assertFalse(self.proof["non_code_only"](["assets/embeds/information.md", "elo_bot/features/embeds/static.py"]))
        self.assertFalse(self.proof["non_code_only"](["tests/test_embed_commands.py"]))
        self.assertFalse(self.proof["non_code_only"](["docs/change.md", "tests/_shared.py"]))
        self.assertFalse(self.proof["non_code_only"](["docs/change.md", "tests/conftest.py"]))
        self.assertFalse(self.proof["non_code_only"](["docs/change.md", "tests/fixtures/helper.py"]))
        self.assertFalse(self.proof["non_code_only"](["docs/example.py"]))

    def test_scoped_tests_selects_minimal_tests_and_falls_back_on_shared_code(self) -> None:
        self.assertEqual(self.proof["scoped_tests"](self.root, ["docs/testing.md"]), [])
        self.assertEqual(
            self.proof["scoped_tests"](self.root, ["assets/embeds/information.md"]),
            ["tests/test_embed_commands.py"],
        )
        self.assertEqual(
            self.proof["scoped_tests"](self.root, ["docs/change.md", "tests/test_embed_commands.py"]),
            ["tests/test_embed_commands.py"],
        )
        self.assertEqual(
            self.proof["scoped_tests"](self.root, ["elo_bot/features/seasons/ongoing.py"]),
            ["tests/test_season_calendar.py"],
        )
        self.assertIsNone(self.proof["scoped_tests"](self.root, ["elo_bot/db/player_models.py"]))
        self.assertIsNone(self.proof["scoped_tests"](self.root, ["requirements.txt"]))
        self.assertIsNone(self.proof["scoped_tests"](self.root, ["tests/_contexts.py"]))
        self.assertIsNone(self.proof["scoped_tests"](self.root, ["docs/change.md", "tests/_shared.py"]))
        self.assertIsNone(self.proof["scoped_tests"](self.root, ["docs/change.md", "tests/conftest.py"]))
        self.assertIsNone(self.proof["scoped_tests"](self.root, ["docs/change.md", "tests/fixtures/helper.py"]))
        self.assertIsNone(self.proof["scoped_tests"](self.root, ["docs/change.md", "tests/test_deleted.py"]))
        self.assertIsNone(self.proof["scoped_tests"](self.root, ["docs/example.py"]))

    def test_scoped_tests_tracks_from_imports_and_transitive_dependents(self) -> None:
        (self.root / "elo_bot/features/seasons").mkdir(parents=True)
        (self.root / "elo_bot/extensions").mkdir(parents=True)
        (self.root / "elo_bot/features/seasons/ongoing.py").write_text("X = 1\n")
        (self.root / "elo_bot/extensions/season.py").write_text("from elo_bot.features.seasons import ongoing\n")
        (self.root / "tests/test_season_ext.py").write_text("from elo_bot.extensions import season\n")
        selected = self.proof["scoped_tests"](self.root, ["elo_bot/features/seasons/ongoing.py"])
        self.assertEqual(selected, ["tests/test_season_calendar.py", "tests/test_season_ext.py"])

    def test_docs_assets_receipt_without_regression_is_valid_for_bug_report(self) -> None:
        task = fixtures.PublicationTests()
        self.addCleanup(task.doCleanups)
        task.setUp()
        suite = {**verified_suite(0), "tier": "docs_assets", "selected_tests": [], "regressions": []}
        receipt = V["record"](task.store, {
            "issue": 92, "branch": "helio/issue-92", "route": "bug-report",
            "head": task.github.head, "base": "b" * 40,
            "authority": V["digest"](json.dumps(task.proof, sort_keys=True)),
            "authority_proof": task.proof,
            "scope": fixtures.M["digest"](task.github.issue["body"]),
            "job": "issue-92", "generation": None,
        }, suite)
        self.assertTrue(receipt)
