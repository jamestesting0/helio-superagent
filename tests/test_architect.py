"""Offline admission, revision, disclosure and opt-in review boundaries."""
import hermetic  # noqa: F401
import datetime
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_bugfix_autonomy import FakeGitHub, StateCase, SCRIPTS

READER = runpy.run_path(str(SCRIPTS / "helio_architect_reader.py"))
ANSWER = {"status": "ready", "decision": "Reuse existing ordering.", "impact": "Paging and links",
          "verification": "Check the second page", "references": ["sort.py:1-2"],
          "summary": "Use the same order for pages and links."}


class ReaderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()
        git("init", "-q")
        (self.root / "sort.py").write_text("def order(items):\n    return sorted(items)\n")
        (self.root / "outside.py").symlink_to("/etc/hostname")
        (self.root / ".env").write_text("example")
        (self.root / "secrets.py").write_text("private")
        git("add", ".")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "Shared order")
        self.rev = git("rev-parse", "HEAD")
        (self.root / "sort.py").write_text("uncommitted")
        self.snapshot = READER["Snapshot"](self.root, self.rev)

    def test_guidance_is_in_the_first_design_packet(self):
        (self.root / "AGENTS.md").write_text("See [UI](docs/ui.md) before changing any visible screen.")
        (self.root / "docs").mkdir()
        (self.root / "docs/ui.md").write_text("Use the existing profile label format.")
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()
        git("add", "AGENTS.md", "docs")
        git("-c", "user.name=Test", "-c", "user.email=t@example.org", "commit", "-qm", "Rules")
        snapshot = READER["Snapshot"](self.root, git("rev-parse", "HEAD"))
        def model(packet, timeout):
            self.assertIn("existing profile label", str(packet["evidence"]))
            return {**ANSWER, "references": ["docs/ui.md:1"]}
        snapshot.review("Adjust visible UI labels", model=model)

    def test_one_timeout_retry_inside_design_budget_only(self):
        calls = []
        def model(packet, timeout):
            calls.append(timeout)
            if len(calls) == 1:
                raise subprocess.TimeoutExpired("omo", timeout)
            return {**ANSWER, "references": [], "status": "needs_evidence"}
        self.snapshot.review("sort", model=model)
        self.assertEqual(len(calls), 2)
        self.assertLess(calls[0], 300)
        self.assertLessEqual(calls[1], 300)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.snapshot.review("sort", model=lambda *_: (_ for _ in ()).throw(subprocess.TimeoutExpired("omo", 1)))

    def test_reads_only_pinned_source_and_verifies_each_line_in_a_range(self):
        self.assertEqual(list(self.snapshot.files), ["sort.py"])
        self.assertNotIn("private", self.snapshot.read({"path": "../secrets.py"}))
        self.assertIn("sort.py:1", self.snapshot.read({"search": "def order"}))
        self.assertFalse(self.snapshot.verified("sort.py:1-2"))
        self.assertIn("sorted(items)", self.snapshot.read({"path": "sort.py"}))
        self.assertIn("Shared order", self.snapshot.read({"history": "sort.py"}))
        self.assertTrue(self.snapshot.verified("sort.py:1-2"))
        self.assertFalse(self.snapshot.verified("sort.py:1-3"))

    def test_an_invented_reference_cannot_claim_a_design(self):
        with self.assertRaisesRegex(ValueError, "evidence"):
            self.snapshot.review("sort", model=lambda *_: ANSWER)
        responses = iter([{"reads": [{"path": "sort.py"}]}, ANSWER])
        self.assertEqual(self.snapshot.review("sort", model=lambda *_: next(responses))["decision"], ANSWER["decision"])

    def test_long_brief_cannot_silently_drop_a_constraint(self):
        result = self.snapshot.review("x" * 16000 + "\nLeave old data unchanged.",
                                      model=lambda *_: self.fail("truncated requirements sent to the model"))
        self.assertEqual(result["status"], "needs_evidence")
        self.assertFalse(result["summary"])

    def test_model_fallback_is_refused_and_worker_credentials_are_absent(self):
        def fake(argv, **kwargs):
            self.assertNotIn("DORI_DISCORD_TOKEN", kwargs["env"])
            msg = {"role": "assistant", "provider": "chatgpt-subscription", "model": "gpt-6.3-astra",
                   "thinkingLevel": "low", "stopReason": "stop"}
            return subprocess.CompletedProcess(argv, 0, json.dumps({"type": "message_end", "message": msg}))
        with patch.dict(os.environ, DORI_DISCORD_TOKEN="private"), patch("subprocess.run", fake):
            with self.assertRaisesRegex(ValueError, "effort"):
                READER["invoke"]({}, 5)


class QueueTests(StateCase):
    def setUp(self):
        super().setUp()
        os.environ["HELIO_ARCHITECT"] = "enforced"
        self.worker = runpy.run_path(str(SCRIPTS / "helio-architect.py"))
        self.env = self.worker["drain"].__globals__
        self.arch = self.worker["A"]
        self.task = self.worker["LANE"]["Task"]("o/r", 21, "Pages", "work", "grant", "discord:9:1")
        self.issue = {"state": "OPEN", "title": "Sort", "body": "Pages and links"}
        self.kicks = []
        self.mock(self.arch["admit"].__globals__, kick=lambda: self.kicks.append(True))
        self.mock(self.worker["P"]["ARCH"]["admit"].__globals__, kick=lambda: self.kicks.append(True))

    def mock(self, target, **values):
        patcher = patch.dict(target, values)
        patcher.start()
        self.addCleanup(patcher.stop)

    def record(self):
        return self.arch["rows"](self.state, "o/r", "issue=21")[0]

    def test_only_one_design_and_one_handoff_after_duplicate_delivery(self):
        from dataclasses import replace
        self.task = replace(self.task, notes="Preserve the current tie break.")
        self.grant()
        self.assertIn("PENDING", self.arch["admit"](self.task, self.issue))
        self.arch["admit"](self.task, self.issue)
        self.assertEqual(self.arch["pending"](self.state, "o/r"), {21})
        launches, reviews = [], []
        self.mock(self.env, git=lambda *args: "a" * 40)
        self.mock(self.worker["P"]["AUTHORITY"], verify=lambda *args: None)
        self.mock(self.worker["READER"], Snapshot=lambda *_: self)
        self.review = lambda *args: reviews.append(args) or dict(ANSWER)
        self.mock(self.worker["LANE"], start=lambda task, project: launches.append(task) or ("test", "LAUNCHED"))
        self.mock(self.env, GITHUB=type("GH", (), {"plan_comment": lambda _, n: (self.issue, None, "", ""),
                                                  "run": lambda *args: "[]"})())
        self.worker["drain"]()
        self.worker["drain"]()
        self.assertEqual((len(launches), len(reviews)), (1, 1), self.record())
        self.assertIn(self.task.notes, reviews[0][0])
        self.assertIn("Reuse existing ordering", launches[0].design)
        self.assertEqual(self.record()["status"], "ready")
        self.assertEqual(self.arch["pending"](self.state, "o/r"), set())

    def test_shadow_never_waits_or_publishes(self):
        os.environ["HELIO_ARCHITECT"] = "advisory"
        self.assertIsNone(self.arch["admit"](self.task, self.issue))
        self.assertEqual(self.arch["pending"](self.state, "o/r"), set())
        self.assertEqual(self.record()["mode"], "advisory")

    def test_changed_scope_discards_late_model_completion(self):
        self.arch["admit"](self.task, self.issue)
        earlier = self.record()
        self.arch["admit"](self.task, {**self.issue, "body": "Changed"})
        self.assertFalse(self.arch["update"](self.state, earlier, "ready"))
        self.assertEqual(self.record()["status"], "superseded")

    def test_no_assessment_on_ordinary_retries_and_exactly_one_when_requested(self):
        candidate = self.arch["candidate"]
        candidate("o/r", 21, "a", "b", "branch")
        self.assertFalse(self.kicks)
        for _ in range(2):
            self.arch["enqueue"](self.state, "o/r", 21, "11", "requested", {}, "scope", before=True)
            with self.assertRaisesRegex(ValueError, "pending"):
                candidate("o/r", 21, "a", "b", "branch")
        self.arch["require_clear"]("o/r", 22)
        self.assertEqual(len(self.kicks), 1)
        self.arch["update"](self.state, self.record(), "ready")
        candidate("o/r", 21, "a", "c", "branch")
        self.assertEqual(len(self.kicks), 1)
        self.assertEqual(self.record()["revision"], "b")

    def test_pending_background_sync_defers_without_weakening_scope_check(self):
        window = self.arch["publication_window"]
        with window(self.state, 21), window(self.state, 21, sync=True) as ready:
            self.assertFalse(ready)
        with window(self.state, 21, sync=True) as ready:
            self.assertTrue(ready)

    def test_uncertain_optional_call_is_never_replayed_by_the_sweep(self):
        self.arch["enqueue"](self.state, "o/r", 21, "11", "requested", {}, "scope", revision="a")
        self.arch["update"](self.state, self.record(), "designing")
        self.worker["drain"]()
        self.assertEqual(self.record()["status"], "unavailable")
        self.arch["require_clear"]("o/r", 21)
        self.assertEqual(len(self.arch["upkeep"](self.state, "o/r")), 1)
        self.assertFalse(self.arch["upkeep"](self.state, "o/r"))

    def test_no_review_for_ineligible_bug(self):
        start = self.worker["BUG"]["start"]
        args = type("Args", (), dict(issue=21, skip="Log only"))
        start(args, FakeGitHub(), None, datetime.datetime.now(datetime.timezone.utc))
        self.assertFalse(self.kicks)
        self.assertFalse(self.arch["rows"](self.state, "o/r", "issue=21"))

    def test_unrelated_or_quoted_text_cannot_order_an_optional_review(self):
        from types import SimpleNamespace
        proof = {"payload": {"channel_id": "9"}, "live": {"content": "Implement this.\n> Review before opening."},
                 "owner": "1", "trusted": set(), "channel_ok": True, "verify_source": lambda *_: "1"}
        self.mock(self.worker["P"], discord_message=lambda *_: proof)
        with self.assertRaisesRegex(ValueError, "original review request"):
            self.worker["request"](SimpleNamespace(channel="9", message="10", quote="Review before opening."))
        self.assertFalse(self.kicks)

    def test_requested_review_uses_only_the_selected_focus_and_honors_cancellation_during_a_read(self):
        from types import SimpleNamespace
        focus = "Review the paging fallback."
        source = {"payload": {"channel_id": "9"}, "live": {"content": focus + " Unrelated conversation."},
                  "owner": "1", "trusted": set(), "channel_ok": True, "verify_source": lambda *_: "1"}
        self.mock(self.worker["P"], discord_message=lambda *_: source)
        self.mock(self.env, GITHUB=type("GH", (), {"issue": lambda _, n: self.issue})())
        self.mock(self.worker["READER"], Snapshot=lambda *_: self)
        args = SimpleNamespace(command="review", channel="9", message="10", quote=focus, issue=21,
                               pr=None, before_publish=False)
        self.worker["request"](args)
        self.arch["candidate"]("o/r", 21, "a", "b", "branch")

        def while_reading(context, base):
            self.assertIn(focus, context)
            self.assertNotIn("Unrelated conversation", context)
            source["live"]["content"] = "Cancel that review."
            self.worker["request"](SimpleNamespace(command="cancel", channel="9", message="11",
                                    quote="Cancel that review.", issue=21, request="10"))
            return dict(ANSWER)

        self.review = while_reading
        self.worker["drain"]()
        self.assertEqual(self.record()["status"], "cancelled")
        self.assertEqual(self.record()["result"], "{}")

    def test_recovering_superseded_work_never_spends_another_model_call(self):
        self.arch["admit"](self.task, self.issue)
        row = self.record()
        self.arch["update"](self.state, row, "superseded")
        self.assertNotIn(21, self.arch["pending"](self.state, "other/repo"))
        self.assertFalse(self.arch["upkeep"](self.state, "other/repo"))
        self.assertEqual(len(self.arch["upkeep"](self.state, "o/r")), 1)
        self.worker["drain"]()
        self.assertEqual(self.record()["status"], "superseded")

    def test_sensitive_or_unsupported_issue_summary_is_omitted(self):
        check = self.arch["safe_summary"]
        for unsafe in ("Call @everyone", "See https://example.invalid", "Use SecretKey", "Expose confidential details",
                       "See ../account.py", "Repeat this " * 25):
            self.assertEqual(check(unsafe, "Sort by score."), "")
        self.assertEqual(check(ANSWER["summary"], "Pages and links"), ANSWER["summary"])

    def test_approval_is_rechecked_before_dispatch_and_never_turned_into_a_direct_grant(self):
        from dataclasses import replace
        task = replace(self.task, plan_proof={"revision": "1", "message": "10"}, plan_hash="original")
        self.arch["admit"](task, self.issue)
        self.mock(self.env, GITHUB=type("GH", (), {"plan_comment": lambda _, n: (self.issue, None, "", "changed")})())
        self.mock(self.worker["P"], state=lambda *_: ("PLAN_APPROVED", {}), content_hash=lambda _: "changed")
        self.worker["drain"]()
        self.assertEqual(self.record()["status"], "superseded")
        self.assertFalse(self.work["pending_work"]("o/r")[0])

    def test_advisory_sample_stops_without_promoting_or_holding_workers(self):
        from dataclasses import replace
        os.environ["HELIO_ARCHITECT"] = "advisory"
        for number in range(12):
            self.assertIsNone(self.arch["admit"](replace(self.task, issue=number + 1), self.issue))
        self.assertEqual(len(self.arch["rows"](self.state, "o/r", "mode='advisory'")), 10)
        self.assertEqual(len(self.kicks), 10)

    def test_selective_main_move_invalidation_only_supersedes_relevant_or_unknown_changes(self):
        rev1, rev2 = "a" * 40, "b" * 40
        design = {"references": ["elo_bot/commands/profile.py:12"]}
        cases = [
            ("elo_bot/utils/unrelated.py\0", False),
            ("elo_bot/commands/profile.py\0", True),
            ("elo_bot/commands/sibling.py\0", True),
            ("AGENTS.md\0", True),
            ("docs/bot-ui.md\0", True),
            ("requirements.txt\0", True),
            ("", True),  # empty/unknown diff fails closed
        ]
        for diff_out, expected in cases:
            with self.subTest(diff=diff_out):
                self.mock(self.env, git=lambda *args, out=diff_out: out)
                self.assertEqual(self.worker["relevant_change"](rev1, rev2, design), expected)
        # Empty revision, missing references, --no-renames check, or git error always fail closed.
        seen_args = []
        self.mock(self.env, git=lambda *args: seen_args.append(args) or "elo_bot/utils/unrelated.py\0")
        self.assertTrue(self.worker["relevant_change"]("", rev2, design))
        self.assertFalse(self.worker["relevant_change"](rev1, rev2, design))
        self.assertIn("--no-renames", seen_args[-1])
        self.assertTrue(self.worker["relevant_change"](rev1, rev2, {"references": []}))
        self.mock(self.env, git=lambda *args: (_ for _ in ()).throw(RuntimeError("git failed")))
        self.assertTrue(self.worker["relevant_change"](rev1, rev2, design))

    def test_two_architect_slots_can_review_distinct_issues_concurrently(self):
        import threading
        from dataclasses import replace
        os.environ["HELIO_ARCHITECT"] = "advisory"
        self.grant(21); self.grant(22)
        self.arch["admit"](replace(self.task, issue=21), self.issue)
        self.arch["admit"](replace(self.task, issue=22), self.issue)
        self.mock(self.env, git=lambda *args: "a" * 40)
        self.mock(self.worker["P"]["AUTHORITY"], verify=lambda *args: None)
        self.mock(self.env, GITHUB=type("GH", (), {"plan_comment": lambda _, n: (self.issue, None, "", ""),
                                                   "run": lambda *args: "[]"})())
        barrier = threading.Barrier(2, timeout=5)
        seen = []
        class ConcurrentSnap:
            def __init__(self, project, rev): pass
            def review(self, ctx, base):
                barrier.wait()
                seen.append(ctx[:20])
                return dict(ANSWER)
        self.mock(self.worker["READER"], Snapshot=ConcurrentSnap)
        threads = [threading.Thread(target=self.worker["drain"]) for _ in range(2)]
        for t in threads: t.start()
        for t in threads: t.join(5)
        self.assertEqual(len(seen), 2)
        statuses = {r["issue"]: r["status"] for r in self.arch["rows"](self.state, "o/r", "issue IN (21,22)")}
        self.assertEqual(statuses, {21: "ready", 22: "ready"})
