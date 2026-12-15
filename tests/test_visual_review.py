import hermetic  # noqa: F401  # must precede anything that reads HOME or PATH
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
V = runpy.run_path(str(ROOT / "scripts/helio_visual_review.py"))

SCREENS = '''
import bot
from tests._visual import screen
def label(): return screen("Label", "/label", bot.LABEL)
def icon(): return screen("Icon", "/icon", "", image="https://assets.example/icon.png")
SCREENS = {"label": label, "icon": icon}
'''
HELPER = '''
def screen(title, where, content, image=None):
    embeds = [{"image": {"url": image}}] if image else []
    return {"title": title, "where": where, "message": {"content": content, "embeds": embeds}, "files": {},
            "names": {}, "now": "2026-12-07T12:00:00+00:00", "bot": {"name": "Bot", "avatar": "assets/bot.png"},
            "local_assets": {"https://assets.example/": "assets/"}}
'''


class CaptureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.dir)], check=True)
        self.repo = self.dir / "repo"
        self.git("init", "-q", "-b", "main", str(self.repo), cwd=self.dir)
        self.write("tests/__init__.py", "")
        self.write("tests/_visual.py", HELPER)
        self.write("tests/_visual_demo.py", SCREENS)
        self.write("bot.py", "LABEL = 'Pick'\n")
        self.write("assets/bot.png", "bot")
        self.write("assets/icon.png", "old icon")
        self.base = self.commit()
        self.rendered: list[str] = []

    def git(self, *argv: str, cwd: Path | None = None) -> str:
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *argv], cwd=cwd or self.repo,
                              check=True, capture_output=True, text=True).stdout.strip()

    def write(self, name: str, text: str) -> None:
        (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / name).write_text(text)

    def commit(self) -> str:
        self.git("add", "-A")
        self.git("commit", "-qm", "change")
        return self.git("rev-parse", "HEAD")

    def render(self, captures: Path, out: Path) -> None:
        for capture in sorted(captures.iterdir()):
            self.rendered.append(capture.name)
            (out / f"{capture.name}.png").write_bytes(b"png")

    def review(self, head: str):
        return V["review"](self.repo, self.base, head, Path(sys.executable), self.dir / "out", render=self.render)

    def test_proposal_renders_only_selected_builder_without_touching_checkout(self):
        patch_file = self.dir / "proposal.diff"
        patch_file.write_text("--- a/bot.py\n+++ b/bot.py\n@@ -1 +1 @@\n-LABEL = 'Pick'\n+LABEL = 'Choose'\n")
        out = self.dir / "proposal"
        V["proposal"](self.repo, self.base, Path(sys.executable), out, ["label"], patch_file, self.render)
        self.assertEqual(self.rendered, ["label"])
        self.assertEqual(json.loads((out / "label.json").read_text())["message"]["content"], "Choose")
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual((self.repo / "bot.py").read_text(), "LABEL = 'Pick'\n")
        self.assertEqual(self.git("worktree", "list").count(self.base[:7]), 1)

    def test_retries_reuse_only_intact_matching_captures_and_render_again(self):
        self.write("bot.py", "LABEL = 'Choose'\n")
        head = self.commit()
        def render(version="1", fresh=False):
            return V["review"](self.repo, self.base, head, Path(sys.executable), self.dir / "out",
                               self.render, inputs={"version": version}, fresh=fresh)
        with patch.dict(V["review"].__globals__, state_dir=lambda: self.dir), \
                patch.dict(V["review"].__globals__, collect=unittest.mock.Mock(wraps=V["collect"])) as namespace:
            first = render()
            self.assertEqual(render().messages, first.messages)
            self.assertEqual(len(self.rendered), 4)
            self.assertEqual(namespace["collect"].call_count, 1)
            next((self.dir / "visuals").rglob("meta.json")).write_text("{}")
            render()
            render("2")
            render("2", True)
            self.assertEqual(namespace["collect"].call_count, 4)

    def test_catalog_accepts_modal_and_message_payloads_together(self):
        self.write("tests/_visual_modal.py", """from tests._visual import screen
def modal():
    data = screen("Edit", "/edit", "")
    del data["message"]
    data["modal"] = {"title": "Edit profile"}
    return data
SCREENS = {"edit": modal}
""")
        result = self.review(self.commit())
        self.assertEqual(result.messages["label"]["content"], "Pick")
        V["verify_messages"](result.messages, [{"screen": "edit", "label": "title", "path": ["title"],
                                                "equals": "Edit profile"}])

    def test_selected_expectations_reject_format_drift_and_missing_or_wrong_controls(self):
        text = "__**Statistics**__\n**Elo:** `1204`\n**Hitrate:** `2.10⭐ 84.50%`"
        checks = [{"screen": "profile", "label": "stats", "path": ["content"], "equals": text},
                  {"screen": "profile", "label": "sort", "path": ["controls", 0, "disabled"], "equals": False}]
        def verify(content=text, controls=None):
            V["verify_messages"]({"profile": {"content": content, "controls": controls}}, checks)
        controls = [{"disabled": False}]
        verify(controls=controls)
        for old, new in (("1204", "1,204"), ("**Elo:**", "**Elo**"), ("__", ""), ("⭐", "`<:star:123>`")):
            with self.assertRaisesRegex(V["Refused"], "stats"):
                verify(text.replace(old, new), controls)
        for bad in ([], [{"disabled": 0}], [{"disabled": True}]):
            with self.assertRaises(V["Refused"]):
                verify(controls=bad)

    def test_changed_new_and_unchanged_screens_are_told_apart(self):
        # Bot code changes the label; a new screen needs a builder main does not have, so it fails there.
        self.write("bot.py", "LABEL = 'Choose'\ndef extra(): return 'x'\n")
        self.write("tests/_visual_extra.py", "import bot\nfrom tests._visual import screen\n"
                   "SCREENS = {'extra': lambda: screen('Extra', '/x', bot.extra())}\n")
        result = self.review(self.commit())
        self.assertEqual([(screen.key, screen.before is not None) for screen in result.screens],
                         [("label", True), ("extra", False)])
        self.assertEqual(result.counts, {"changed": 1, "new": 1})
        self.assertEqual(sorted(self.rendered), ["extra--after", "label--after", "label--before"])
        self.assertEqual(len(result.digest), 64)

    def test_a_new_screen_importing_new_code_leaves_its_modules_other_screens_unchanged(self):
        # Head's demo module imports a name main lacks, so it cannot import on base; label and icon did not change.
        self.write("bot.py", "LABEL = 'Pick'\ndef reminder(): return 'soon'\n")
        self.write("tests/_visual_demo.py", SCREENS.replace("import bot\n", "import bot\nfrom bot import reminder\n")
                   .replace('SCREENS = {', 'SCREENS = {"reminder": lambda: screen("Reminder", "/r", reminder()), '))
        result = self.review(self.commit())
        self.assertEqual([(screen.key, screen.before) for screen in result.screens], [("reminder", None)])
        self.assertEqual(self.rendered, ["reminder--after"])

    def test_an_image_only_change_under_local_assets_counts_as_changed(self):
        # ASSETS_URL serves main, so the payload's URL is identical; only the file in each tree differs.
        self.write("assets/icon.png", "new icon")
        result = self.review(self.commit())
        self.assertEqual([screen.key for screen in result.screens], ["icon"])

    def test_nothing_changed_renders_nothing(self):
        self.write("README", "docs only")
        result = self.review(self.commit())
        self.assertEqual((result.screens, result.digest, self.rendered), ((), "", []))

    def test_non_fixture_change_skips_redundant_second_base_capture(self):
        self.write("bot.py", "LABEL = 'Choose'\n")
        self.write("tests/test_unit_only.py", "import unittest\nclass U(unittest.TestCase):\n    def test_x(self): pass\n")
        head = self.commit()
        with patch.dict(V["collect"].__globals__, capture=unittest.mock.Mock(wraps=V["capture"])) as ns:
            result = self.review(head)
            self.assertEqual([s.key for s in result.screens], ["label"])
            self.assertEqual(ns["capture"].call_count, 2)
        self.write("tests/_visual_demo.py", SCREENS.replace('"/label"', '"/label2"'))
        head2 = self.commit()
        with patch.dict(V["collect"].__globals__, capture=unittest.mock.Mock(wraps=V["capture"])) as ns:
            result = self.review(head2)
            self.assertEqual([s.key for s in result.screens], ["label"])
            self.assertEqual(ns["capture"].call_count, 3)

    def test_a_screen_failing_on_head_refuses_with_its_name(self):
        self.write("tests/_visual_demo.py", SCREENS.replace('def label(): return', 'def label(): raise KeyError("missing fixture"); return'))
        with self.assertRaisesRegex(V["Refused"], r"label: KeyError: 'missing fixture'"):
            self.review(self.commit())

    def test_a_network_call_in_a_screen_fails_with_its_name_instead_of_hanging(self):
        self.write("tests/_visual_demo.py", SCREENS.replace(
            'def label(): return', 'def label():\n    import socket; socket.create_connection(("192.0.2.1", 80))\n    return'))
        with self.assertRaisesRegex(V["Refused"], r"label: OSError: visual screens run offline"):
            self.review(self.commit())

    def test_a_capture_cannot_read_files_outside_the_repository(self):
        # The capture is published on a public PR.
        self.write("tests/_visual_demo.py", SCREENS.replace(
            "https://assets.example/icon.png", "https://assets.example/../../secret.png"))
        with self.assertRaisesRegex(V["Refused"], r"icon: ValueError: .* points outside the repository"):
            self.review(self.commit())

    def test_moving_an_asset_out_of_assets_counts_as_touched(self):
        self.git("mv", "assets/icon.png", "icon.png")
        self.assertTrue(V["touched"](self.repo, self.base, self.commit()))

    def test_attachment_names_cannot_write_outside_the_capture(self):
        self.write("tests/_visual_demo.py", SCREENS.replace(
            'def label(): return screen("Label", "/label", bot.LABEL)',
            'def label():\n    data = screen("Label", "/label", bot.LABEL)\n    data["files"] = {"../../x.png": b"x"}\n    return data'))
        with self.assertRaisesRegex(V["Refused"], r"label: ValueError: attachment name"):
            self.review(self.commit())

    def test_anything_the_bot_may_load_and_screen_fixtures_count_as_touched(self):
        """Code moved out of elo_bot/ (a new package, a root module) must still be reviewed."""
        for path, expected in (("elo_bot/x.py", True), ("assets/a.png", True), ("tests/_visual_x.py", True),
                               ("tests/_fixture.py", True), ("bot/x.py", True), ("beta.py", True),
                               ("tests/__init__.py", False), ("tests/test_x.py", False), ("docs/x.md", False),
                               ("README.md", False), (".github/workflows/ci.yml", False)):
            with self.subTest(path=path):
                self.git("checkout", "-q", "--detach", self.base)
                self.write(path, path)
                self.assertEqual(V["touched"](self.repo, self.base, self.commit()), expected)


URL = "https://github.com/o/r/pull/8"
HEAD = "a" * 40
BASE = "c" * 40
BRANCH = "helio/issue-8"


def ours(id: str, digest: str = "e" * 64, minimized: bool = False, author: bool = True) -> dict:
    return {"id": id, "body": f"{V['MARKER']}{digest} -->\nold", "isMinimized": minimized, "viewerDidAuthor": author}


class FakeGitHub:
    """GitHub's comment list, pages of `page` comments, and gh's attachment rewrite."""

    def __init__(self, comments: list[dict], page: int = 100):
        self.comments, self.calls, self.page, self.head, self.main = comments, [], page, HEAD, BASE
        self.upload = lambda body: body.replace("](./", "](https://github.com/user-attachments/assets/")
        self.fail_after_posting = False
        self.head_after_posting = ""
        self.main_after_posting = ""

    def __call__(self, argv: list[str], cwd: Path | None) -> str:
        self.calls.append(argv[:3])
        if argv[:3] == ["gh", "api", "graphql"] and any("minimizeComment" in part for part in argv):
            target = next(part.removeprefix("id=") for part in argv if part.startswith("id="))
            next(comment for comment in self.comments if comment["id"] == target)["isMinimized"] = True
            return "{}"
        if argv[:3] == ["gh", "api", "graphql"]:
            start = int(next((part.removeprefix("after=") for part in argv if part.startswith("after=")), "0"))
            nodes = self.comments[start:start + self.page]
            more = start + self.page < len(self.comments)
            return json.dumps({"data": {"repository": {"pullRequest": {"headRefOid": self.head, "headRefName": BRANCH,
                "baseRef": {"target": {"oid": self.main}}, "comments": {
                "pageInfo": {"hasNextPage": more, "endCursor": str(start + self.page)}, "nodes": nodes}}}}})
        if argv[:3] == ["gh", "pr", "comment"]:
            assert cwd is not None
            body = (cwd / argv[argv.index("--body-file") + 1]).read_text()
            self.comments.append({"id": f"C{len(self.comments)}", "body": self.upload(body), "isMinimized": False,
                                  "viewerDidAuthor": True})
            self.head = self.head_after_posting or self.head
            self.main = self.main_after_posting or self.main
            if self.fail_after_posting:
                raise V["Refused"]("upload failed for 1 file")
            return ""
        raise AssertionError(argv)


class PostTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.dir)], check=True)
        state = patch.dict(os.environ, {"DORI_STATE_DIR": str(self.dir / "state")})
        state.start()
        self.addCleanup(state.stop)
        screens = (V["Screen"]("a", "A", "/a", self.dir / "a--before.png", self.dir / "a--after.png"),
                   V["Screen"]("b", "B", "/b", None, self.dir / "b--after.png"))
        for name in ("a--before", "a--after", "b--after"):
            (self.dir / f"{name}.png").write_bytes(name.encode())
        self.review = V["Review"](screens, "d" * 64, self.dir, {"changed": 1, "new": 1})

    def test_one_section_per_place_shows_an_identical_before_once_and_names_states_apart(self):
        """PR 77: two states of /player profile shared a title and an identical Before, so the comment repeated both."""
        where = "/player profile during API maintenance"
        for name, data in (("cached--before", b"old"), ("unknown--before", b"old"), ("cached--after", b"one"),
                           ("unknown--after", b"two"), ("help--before", b"h0"), ("help--after", b"h1")):
            (self.dir / f"{name}.png").write_bytes(data)
        review = V["Review"]((
            V["Screen"]("player_profile_cached", "Player profile", where, self.dir / "cached--before.png", self.dir / "cached--after.png"),
            V["Screen"]("help_page", "Help | page 1", "/help", self.dir / "help--before.png", self.dir / "help--after.png"),
            V["Screen"]("player_profile_unknown", "Player profile", where, self.dir / "unknown--before.png", self.dir / "unknown--after.png"),
            V["Screen"]("added", "Added", "/help", None, self.dir / "b--after.png"),
        ), "d" * 64, self.dir, {"changed": 3, "new": 1})
        body, images = V["comment"](review)
        self.assertEqual(body.count(f"### {where}"), 1)
        self.assertIn("| Player profile cached | ![Player profile cached, before](./cached--before.png) |", body)
        self.assertIn("| Player profile unknown | Same as above | ![Player profile unknown, after](./unknown--after.png) |", body)
        self.assertIn("| Added | New |", body)
        self.assertIn("| Help \\| page 1 |", body)
        self.assertNotIn("unknown--before", body)
        self.assertEqual([path.name for path in images], ["cached--before.png", "cached--after.png", "unknown--after.png",
                                                          "help--before.png", "help--after.png", "b--after.png"])
        gh = FakeGitHub([])
        self.post(gh, review)
        self.assertEqual(gh.comments[-1]["body"].count("](https://github.com/user-attachments/assets/"), 6)

    def post(self, gh: FakeGitHub, review=None, authorize=lambda: None):
        V["hold"](BRANCH, HEAD)  # as submit does before publishing the PR
        return V["post"](URL, self.review if review is None else review, HEAD, BASE, authorize=authorize, command=gh)

    def test_posts_once_then_minimizes_the_previous_set_after_verifying(self):
        old = ours("OLD")
        gh = FakeGitHub([old])
        self.assertEqual(self.post(gh), "VISUALS_POSTED screens=2 1 changed, 1 new")
        self.assertEqual(gh.comments[-1]["body"].count("](https://github.com/user-attachments/assets/"), 3)
        self.assertTrue(old["isMinimized"])
        self.assertEqual(self.post(gh), "VISUALS_POSTED screens=2 1 changed, 1 new")
        self.assertEqual(gh.calls.count(["gh", "pr", "comment"]), 1)
        self.assertFalse(V["pending"](BRANCH, HEAD))

    def test_a_partial_upload_is_minimized_refused_and_left_pending_for_readiness(self):
        old = ours("OLD")
        gh = FakeGitHub([old])
        gh.upload = lambda body: body.replace("](./a--before.png", "](https://github.com/user-attachments/assets/x", 1)
        gh.fail_after_posting = True  # gh exits non-zero after posting what did upload
        with self.assertRaisesRegex(V["Refused"], "did not keep every image.*upload failed"):
            self.post(gh)
        self.assertTrue(gh.comments[-1]["isMinimized"])
        self.assertFalse(old["isMinimized"])
        self.assertTrue(V["pending"](BRANCH, HEAD))
        self.assertFalse(V["pending"](BRANCH, "b" * 40))

    def test_a_failed_command_whose_comment_did_post_completely_counts_as_posted(self):
        gh = FakeGitHub([])
        gh.fail_after_posting = True  # e.g. the response was lost
        self.assertEqual(self.post(gh), "VISUALS_POSTED screens=2 1 changed, 1 new")
        self.assertFalse(V["pending"](BRANCH, HEAD))

    def test_old_renders_beyond_the_first_page_are_still_found(self):
        comments = [ours("OLD")] + [{"id": f"N{index}", "body": "chat", "isMinimized": False, "viewerDidAuthor": False}
                                    for index in range(5)]
        gh = FakeGitHub(comments, page=2)
        self.assertIsNone(self.post(gh, V["Review"]()))
        self.assertTrue(comments[0]["isMinimized"])

    def test_no_changed_screen_minimizes_stale_renders_and_posts_nothing(self):
        gh = FakeGitHub([ours("OLD")])
        self.assertIsNone(self.post(gh, V["Review"]()))
        self.assertTrue(gh.comments[0]["isMinimized"])
        self.assertNotIn(["gh", "pr", "comment"], gh.calls)

    def test_only_complete_markers_on_helios_own_comments_are_touched(self):
        forged = ours("X", "d" * 64, author=False)
        forged["body"] += "](https://github.com/user-attachments/assets/" * 3
        quoted = {"id": "Q", "body": f"{V['MARKER']}see the bot's comment", "isMinimized": False, "viewerDidAuthor": True}
        gh = FakeGitHub([forged, quoted])
        self.post(gh)
        self.assertIn(["gh", "pr", "comment"], gh.calls)
        self.assertFalse(forged["isMinimized"] or quoted["isMinimized"])

    def test_a_stale_submit_changes_nothing_once_the_head_moved(self):
        newer = ours("NEW", "f" * 64)
        gh = FakeGitHub([newer])
        gh.head = "b" * 40
        V["hold"](BRANCH, gh.head)
        with self.assertRaisesRegex(V["Refused"], "rerun submit for the current head"):
            self.post(gh)
        self.assertEqual((gh.comments, newer["isMinimized"]), ([newer], False))
        self.assertTrue(V["pending"](BRANCH, gh.head))  # the newer head's own hold is untouched

    def test_the_same_head_verified_against_an_older_main_changes_nothing(self):
        # Two submits of one head: the one compared with the older main must not replace the newer renders.
        newer = ours("NEW", "f" * 64)
        gh = FakeGitHub([newer])
        gh.main = "d" * 40
        with self.assertRaisesRegex(V["Refused"], "main moved"):
            self.post(gh)
        self.assertEqual((gh.comments, newer["isMinimized"]), ([newer], False))
        self.assertTrue(V["pending"](BRANCH, HEAD))

    def test_a_head_or_main_moving_during_the_upload_hides_only_this_attempts_comment(self):
        # The newer submit owns the PR's visual comment; this one must neither hide it nor leave a second visible.
        for moved, refusal in (("head_after_posting", "rerun submit for the current head"), ("main_after_posting", "main moved")):
            with self.subTest(moved=moved):
                older = ours("OLD")
                gh = FakeGitHub([older])
                setattr(gh, moved, "b" * 40)
                with self.assertRaisesRegex(V["Refused"], refusal):
                    self.post(gh)
                self.assertEqual([comment["isMinimized"] for comment in gh.comments], [False, True])
                self.assertTrue(V["pending"](BRANCH, HEAD))

    def test_a_second_submit_of_the_same_branch_refuses_while_the_first_runs(self):
        with V["exclusive"](BRANCH):
            with self.assertRaisesRegex(V["Refused"], "another submit"):
                with V["exclusive"](BRANCH):
                    pass
            with V["exclusive"]("helio/issue-9"):
                pass
        with V["exclusive"](BRANCH):  # released once the first ends
            pass

    def test_a_lock_that_cannot_be_created_is_a_refusal(self):
        (self.dir / "state").write_text("not a directory")
        with self.assertRaisesRegex(V["Refused"], "cannot lock"):
            with V["exclusive"](BRANCH):
                pass

    def test_a_command_that_times_out_is_a_refusal_so_the_upload_is_read_back(self):
        with self.assertRaisesRegex(V["Refused"], "timed out"):
            V["run"]([sys.executable, "-c", "import time; time.sleep(5)"], self.dir, timeout=0.2)

    def test_authorization_is_checked_before_any_write(self):
        def held():
            raise RuntimeError("held by requester")
        for review, comments in ((None, []), (V["Review"](), [ours("OLD")])):
            with self.subTest(posting=review is None):
                gh = FakeGitHub(comments)
                with self.assertRaisesRegex(RuntimeError, "held by requester"):
                    self.post(gh, review, authorize=held)
                self.assertEqual([call for call in gh.calls if call != ["gh", "api", "graphql"]], [])
                self.assertFalse(any(comment["isMinimized"] for comment in gh.comments))

    def test_readiness_reports_an_unposted_visual_comment_as_a_repair(self):
        readiness = runpy.run_path(str(ROOT / "scripts/helio_pr_readiness.py"))
        gh = FakeGitHub([])
        gh.fail_after_posting = True
        gh.upload = lambda body: body
        with self.assertRaises(V["Refused"]):
            self.post(gh)
        pull = {"number": 8, "url": URL, "headRefName": "helio/issue-8", "headRefOid": HEAD, "baseRefOid": "c" * 40,
                "isDraft": False, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
                "statusCheckRollup": [{"name": "tests", "status": "COMPLETED", "conclusion": "SUCCESS"}]}
        state, observation = readiness["inspect"]("o/r", pull, lambda argv: "")
        self.assertEqual((state, len(observation["repair"])), ("FOLLOWUP_PR_REPAIR", 1))
        self.assertIn("visual review comment", observation["repair"][0])
        self.assertEqual(readiness["inspect"]("o/r", {**pull, "headRefOid": "b" * 40}, lambda argv: "")[0],
                         "FOLLOWUP_PR_READY")


if __name__ == "__main__":
    unittest.main()
