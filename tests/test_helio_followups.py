import hermetic  # noqa: F401  # must precede anything that reads HOME or PATH
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
import runpy
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parent.parent / "scripts/helio-followups.py"
FAKE_GH = """#!{python}
import json, os, subprocess, sys
args = sys.argv[1:]
if os.environ.get("FOLLOWUP_GH_LOG"):
    with open(os.environ["FOLLOWUP_GH_LOG"], "a") as log:
        log.write(" ".join(args[:3]) + "\\n")
issues = {{
    "1": {{"state": "OPEN"}},
    "2": {{"state": "CLOSED", "stateReason": "NOT_PLANNED", "comments": [{{"body": "Out of scope for this season."}}]}},
    "3": {{"state": "CLOSED", "stateReason": "COMPLETED", "closedByPullRequestsReferences": [{{"number": 30}}]}},
    "4": {{"state": "CLOSED", "stateReason": "COMPLETED", "closedByPullRequestsReferences": [{{"number": 40}}]}},
    "5": {{"state": "CLOSED", "stateReason": "COMPLETED", "closedByPullRequestsReferences": []}},
}}
if args[:2] == ["issue", "view"]:
    if os.environ.get("FOLLOWUP_REOPENED") == args[2]:
        issues[args[2]] = {{"state": "OPEN"}}
    print(json.dumps({{"title": "t" + args[2], "url": "u" + args[2], **issues[args[2]]}}))
elif args[:2] == ["pr", "view"]:
    print(json.dumps({{"number": int(args[2]), "state": "MERGED", "mergeCommit": {{"oid": {merges}[args[2]]}}}}))
elif args[:2] == ["pr", "list"]:
    print(os.environ.get("FOLLOWUP_PRS", "[]"))
elif args[:1] == ["api"] and "/branches/main" in args[1]:
    head = subprocess.run(["git", "ls-remote", "origin", "refs/heads/main"], cwd=os.environ["HELIO_PROJECT"],
                          capture_output=True, text=True, check=True).stdout.split()[0]
    print(head)
elif args[:1] == ["api"] and "/compare/" in args[1]:
    import subprocess
    base, head = args[1].split("/compare/")[1].split("?")[0].split("...")
    if head == os.environ.get("FOLLOWUP_UNAVAILABLE_HEAD"):
        sys.exit(3)
    common = subprocess.run(["git", "merge-base", base, head], cwd=os.environ["HELIO_PROJECT"],
                            capture_output=True, text=True, check=True).stdout.strip()
    print(json.dumps({{"merge_base_commit": {{"sha": common}}}}))
else:
    sys.exit(3)
"""


class FollowupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        git = lambda *a, cwd=None: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()
        origin, project = root / "origin.git", root / "project"
        git("init", "--bare", "-b", "main", str(origin))
        git("clone", str(origin), str(project))
        git("config", "user.email", "t@example.invalid", cwd=project); git("config", "user.name", "T", cwd=project)
        commits = []
        for name in ("deployed fix", "newer fix"):
            (project / "f.txt").write_text(name)
            git("add", ".", cwd=project); git("commit", "-m", name, cwd=project)
            commits.append(git("rev-parse", "HEAD", cwd=project))
        git("push", "origin", "main", cwd=project)
        bins = root / "bin"; bins.mkdir()
        (bins / "gh").write_text(FAKE_GH.format(python=sys.executable, merges=json.dumps({"30": commits[0], "40": commits[1]})))
        (bins / "helio").write_text(f"#!/bin/sh\n[ \"$*\" = \"release inspect\" ] || exit 3\necho '{{\"head\": \"{commits[0]}\", \"running_revision\": \"{commits[0]}\", \"active\": true, \"login_evidence\": \"observed\"}}'\n")
        for b in bins.iterdir():
            b.chmod(0o755)
        self.env = {**os.environ, "PATH": f"{bins}:{os.environ['PATH']}", "HELIO_GITHUB_REPO": "o/r",
                    "HELIO_PROJECT": str(project), "DORI_STATE_DIR": str(root / "state")}

    def cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=self.env, timeout=60)

    def subscribe(self, issue, topic, user="7", channel="100"):
        """A topic with one participant whose issue is linked, created through the real schema migration."""
        state = Path(self.env["DORI_STATE_DIR"])
        state.mkdir(parents=True, exist_ok=True)
        migrated = subprocess.run(["bun", str(SCRIPT.parent.parent / "discord-inbound/conversation.ts"), "migrate"],
                                  capture_output=True, text=True, env=self.env, timeout=60)
        self.assertIn("CONVERSATION_MIGRATED", migrated.stdout, migrated.stderr)
        with sqlite3.connect(state / "discord-conversations.sqlite") as db:
            db.execute("""INSERT OR IGNORE INTO conversations(channel_id,user_id,opened_at,last_activity,anchor_message_id,topic,status,issue)
                VALUES(?,?,?,?,?,'report','open',?)""", (channel, user, int(topic), int(topic), topic, f"https://github.com/o/r/issues/{issue}"))
            db.execute("INSERT OR IGNORE INTO topic_participants VALUES(?,?,0,'opened',?,?,1)", (topic, user, channel, topic))
            db.execute("INSERT INTO followups(repo,issue,anchor_message_id,kind,created_at) VALUES('o/r',?,?,'bug',0)", (issue, topic))

    def test_person_keyed_history_migrates_only_open_subscriptions(self):
        path = Path(self.env["DORI_STATE_DIR"]) / "discord-conversations.sqlite"
        path.parent.mkdir(parents=True)
        with sqlite3.connect(path) as db:
            db.execute("""CREATE TABLE followups(repo TEXT,issue INTEGER,user_id TEXT,channel_id TEXT,
                reply_to TEXT,kind TEXT,created_at INTEGER,status TEXT,PRIMARY KEY(repo,issue,user_id))""")
            for issue, status in enumerate(("open", "announced", "done"), start=1):
                db.execute("INSERT INTO followups VALUES('o/r',?,'7','100',?,'bug',0,?)",
                           (issue, str(900 + issue), status))
        result = self.cli("list")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("issue=1 topic=901 kind=bug status=open participants=1", result.stdout)
        with sqlite3.connect(path) as db:
            # An announcement without delivery proof stays history, so it is never re-announced in public.
            self.assertEqual(db.execute("SELECT issue,status FROM followups_legacy ORDER BY issue").fetchall(),
                             [(2, "announced"), (3, "done")])
            self.assertEqual(db.execute("SELECT status,outcome FROM conversations WHERE anchor_message_id='901'").fetchone(),
                             ("resolved", "issue"))

    def native_fixture(self):
        from plan_fixture import stage_source
        root = Path(self.tmp.name)
        state = Path(self.env["DORI_STATE_DIR"])
        stage_source(state, json.dumps({"message_id": "902", "channel_id": "100", "author_id": "7",
                                       "author": "Reporter", "content": "A bug report"}))
        preload = root / "native.ts"
        preload.write_text("""
import { appendFileSync, existsSync, readFileSync, writeFileSync } from "node:fs";
globalThis.fetch = async(input, init) => {
  const url = String(input), method = init?.method ?? "GET";
  appendFileSync(process.env.NATIVE_LOG, JSON.stringify({url, method, body: init?.body})+"\\n");
  if (url.endsWith("/channels/100")) {
    if (process.env.NATIVE_FORBIDDEN === "1") return Response.json({message:"Forbidden"},{status:403});
    return Response.json({id:"100", type:0, guild_id:"1"});
  }
  if (url.endsWith("/channels/100/messages/902")) {
    if (process.env.NATIVE_DELETED === "1") return Response.json({code:10008},{status:404});
    if (process.env.NATIVE_REVOKE === "1") process.env.DORI_DISCORD_ALLOWED="9";
    return Response.json({id:"902",channel_id:"100",author:{id:"7"},content:"A bug report"});
  }
  if (url.endsWith("/users/@me")) return Response.json({id:"999"});
  if (url.includes("/channels/100/messages?")) {
    const file=process.env.NATIVE_ACCEPTED;
    return Response.json(file && existsSync(file) ? [{id:"9902",author:{id:"999"},
      content:JSON.parse(readFileSync(file,"utf8")).content,message_reference:{message_id:"902"}}] : []);
  }
  if (url.endsWith("/channels/100/messages") && method === "POST") {
    if (process.env.NATIVE_POST_FORBIDDEN === "1") return Response.json({message:"Forbidden"},{status:403});
    if (process.env.NATIVE_LOST === "1") {
      if (process.env.NATIVE_ACCEPTED) writeFileSync(process.env.NATIVE_ACCEPTED,init.body);
      throw new Error("Connection lost after native POST");
    }
    return Response.json({id:"9902"});
  }
  throw new Error("Unexpected native request "+url);
};
""")
        self.env.update({"HOME": str(root), "DORI_POLICY_DIR": "", "DORI_DISCORD_TOKEN": "offline",
                         "DORI_DISCORD_OWNER_ID": "100", "DORI_DISCORD_ALLOWED": "100",
                         "DORI_DISCORD_NORMAL_CHANNELS": "100", "DORI_DISCORD_TRUSTED_CHANNELS": "",
                         "DORI_DISCORD_SCOPE_CATEGORY": "", "DORI_DISCORD_IGNORED_CHANNELS": "",
                         "BUN_OPTIONS": f"--preload {preload}", "NATIVE_LOG": str(root / "native-log")})
        self.subscribe(2, "902")
        return root / "native-log"

    def test_deliver_checks_current_outcome_and_completes_from_native_proof_once(self):
        log = self.native_fixture()
        result = self.cli("deliver", "--issue", "2", "--topic", "902")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("NOTIFICATION_SENT channel=100 message=9902", result.stdout)
        self.assertIn("FOLLOWUP_CLOSED", result.stdout)
        second = self.cli("deliver", "--issue", "2", "--topic", "902")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual(sum(call["method"] == "POST" for call in calls), 1)
        with sqlite3.connect(Path(self.env["DORI_STATE_DIR"]) / "discord-conversations.sqlite") as db:
            self.assertEqual(db.execute("SELECT status FROM followups").fetchone()[0], "done")
            self.assertEqual(db.execute("SELECT target,users,reply_id,disposition FROM followup_groups").fetchone(),
                             ("902", '["7"]', "9902", "sent"))

    def test_deleted_target_closes_only_its_subscription_and_reports_once(self):
        log = self.native_fixture()
        self.env["NATIVE_DELETED"] = "1"
        first = self.cli("deliver", "--issue", "2", "--topic", "902")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertIn("NOTIFICATION_UNDELIVERABLE channel=100", first.stdout)
        second = self.cli("deliver", "--issue", "2", "--topic", "902")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertNotIn("NOTIFICATION_UNDELIVERABLE", second.stdout)
        self.assertTrue(all(json.loads(line)["method"] == "GET" for line in log.read_text().splitlines()))

    def test_lost_native_response_recovers_the_same_terminal_send(self):
        log = self.native_fixture()
        self.env.update(NATIVE_LOST="1", NATIVE_ACCEPTED=str(Path(self.tmp.name) / "accepted"))
        first = self.cli("deliver", "--issue", "2", "--topic", "902")
        self.assertEqual(first.returncode, 2, first.stdout + first.stderr)
        second = self.cli("deliver", "--issue", "2", "--topic", "902")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(sum(json.loads(line)["method"] == "POST" for line in log.read_text().splitlines()), 1)

    def test_unproved_native_response_stays_announced_without_a_second_post(self):
        log = self.native_fixture()
        self.env["NATIVE_LOST"] = "1"
        for _ in range(2):
            result = self.cli("deliver", "--issue", "2", "--topic", "902")
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(sum(json.loads(line)["method"] == "POST" for line in log.read_text().splitlines()), 1)
        with sqlite3.connect(Path(self.env["DORI_STATE_DIR"]) / "discord-conversations.sqlite") as db:
            self.assertEqual(db.execute("SELECT status FROM followups").fetchone()[0], "announced")

    def test_stale_unsent_terminal_observation_returns_to_open(self):
        log = self.native_fixture()
        self.assertEqual(self.cli("check").returncode, 0)
        self.env["FOLLOWUP_REOPENED"] = "2"
        result = self.cli("deliver", "--issue", "2", "--topic", "902")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("FOLLOWUP_WAIT", result.stdout)
        self.assertFalse(log.exists())
        with sqlite3.connect(Path(self.env["DORI_STATE_DIR"]) / "discord-conversations.sqlite") as db:
            self.assertEqual(db.execute("SELECT status,announcement FROM followups").fetchone(), ("open", None))

    def test_permission_denial_retains_subscription_without_another_destination(self):
        log = self.native_fixture()
        self.env["NATIVE_FORBIDDEN"] = "1"
        result = self.cli("deliver", "--issue", "2", "--topic", "902")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("NOTIFICATION_PERMISSION_DENIED", result.stdout)
        self.assertTrue(all(json.loads(line)["method"] == "GET" for line in log.read_text().splitlines()))
        with sqlite3.connect(Path(self.env["DORI_STATE_DIR"]) / "discord-conversations.sqlite") as db:
            self.assertEqual(db.execute("SELECT status FROM followups").fetchone()[0], "announced")

    def test_definitively_rejected_post_can_resume_after_permission_is_restored(self):
        log = self.native_fixture()
        self.env["NATIVE_POST_FORBIDDEN"] = "1"
        result = self.cli("deliver", "--issue", "2", "--topic", "902")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.env.pop("NATIVE_POST_FORBIDDEN")
        result = self.cli("deliver", "--issue", "2", "--topic", "902")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sum(json.loads(line)["method"] == "POST" for line in log.read_text().splitlines()), 2)

    def test_policy_revoked_during_target_read_prevents_terminal_send(self):
        log = self.native_fixture()
        self.env["NATIVE_REVOKE"] = "1"
        result = self.cli("deliver", "--issue", "2", "--topic", "902")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertTrue(all(json.loads(line)["method"] == "GET" for line in log.read_text().splitlines()))

    def test_blocked_subscriber_cannot_receive_a_terminal_send(self):
        log = self.native_fixture()
        with sqlite3.connect(Path(self.env["DORI_STATE_DIR"]) / "discord-delivery.sqlite") as db:
            db.execute("""INSERT INTO blocked_users(user_id,source,reason,created_by,created_at)
                VALUES('7','owner','fixture block','100',0)""")
        result = self.cli("deliver", "--issue", "2", "--topic", "902")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("NOTIFICATION_UNDELIVERABLE", result.stdout)
        self.assertFalse(log.exists() and any(json.loads(line)["method"] == "POST" for line in log.read_text().splitlines()))

    def test_live_declined_done_and_waiting(self):
        for issue in range(1, 6):
            self.subscribe(issue, str(900 + issue))
        out = self.cli("check").stdout.splitlines()
        events = {line.split(" ", 1)[0] + ":" + str(json.loads(line.split(" ", 1)[1])["issue"]) for line in out}
        self.assertEqual(events, {"FOLLOWUP_DECLINED:2", "FOLLOWUP_LIVE:3", "FOLLOWUP_DONE:5"})
        page = json.loads(self.cli("show", "2").stdout)
        shown = json.loads(page["content"])[0]
        self.assertEqual((shown["announcement"]["reason"], shown["announcement"]["topic"], shown["participants"]),
                         ("Out of scope for this season.", "902", ["7"]))
        listed = self.cli("list").stdout
        self.assertIn("issue=4 topic=904 kind=bug status=open participants=1", listed)
        self.assertIn("issue=2 topic=902 kind=bug status=announced participants=1", listed)

    def test_unknown_subscription_and_bad_ids_are_refused(self):
        self.subscribe(1, "901")
        self.assertEqual(self.cli("deliver", "--issue", "9", "--topic", "901").returncode, 1)
        self.assertEqual(self.cli("deliver", "--issue", "1", "--topic", "abc").returncode, 2)

    def test_one_check_reads_a_shared_issue_once_and_announces_each_topic(self):
        log = Path(self.tmp.name) / "gh-reads"
        self.env["FOLLOWUP_GH_LOG"] = str(log)
        self.subscribe(2, "902", user="7")
        self.subscribe(2, "912", user="8")
        result = self.cli("check")
        self.assertEqual(result.returncode, 0, result.stderr)
        events = [json.loads(line.split(" ", 1)[1]) for line in result.stdout.splitlines() if line.startswith("FOLLOWUP_DECLINED ")]
        self.assertEqual({event["topic"] for event in events}, {"902", "912"})
        self.assertEqual([line for line in log.read_text().splitlines() if line.startswith("issue ")], ["issue view 2"])

    def test_open_pr_readiness_tracks_base_drift_ci_and_unknown_state(self):
        project = Path(self.env["HELIO_PROJECT"])
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=project, check=True, capture_output=True, text=True).stdout.strip()
        parent = subprocess.run(["git", "rev-parse", "HEAD^"], cwd=project, check=True, capture_output=True, text=True).stdout.strip()
        passing = [{"name": "unit", "status": "COMPLETED", "conclusion": "SUCCESS"}]
        pull = {"number": 20, "url": "https://github.com/o/r/pull/20", "state": "OPEN",
                "headRefName": "helio/issue-20", "headRefOid": head, "baseRefName": "main", "baseRefOid": head,
                "isCrossRepository": False, "isDraft": False, "mergeable": "MERGEABLE",
                "mergeStateStatus": "CLEAN", "statusCheckRollup": passing}
        cases = [
            ({}, "FOLLOWUP_PR_READY"),
            # Behind main is ready: `helio merge` tests the combination with current main (2026-11-13, PR #20).
            ({"headRefOid": parent}, "FOLLOWUP_PR_READY"),
            ({"headRefOid": parent, "baseRefOid": parent}, "FOLLOWUP_PR_READY"),
            ({"mergeable": "CONFLICTING", "mergeStateStatus": "DIRTY"}, "FOLLOWUP_PR_REPAIR"),
            ({"mergeable": "UNKNOWN", "mergeStateStatus": "UNKNOWN"}, "FOLLOWUP_PR_WAIT"),
            ({"statusCheckRollup": [{"name": "unit", "status": "IN_PROGRESS"}]}, "FOLLOWUP_PR_WAIT"),
            ({"statusCheckRollup": [{"name": "unit", "status": "COMPLETED", "conclusion": "FAILURE"}]}, "FOLLOWUP_PR_REPAIR"),
            ({"statusCheckRollup": []}, "FOLLOWUP_PR_REPAIR"),
        ]
        for changes, expected in cases:
            with self.subTest(changes=changes):
                self.env["FOLLOWUP_PRS"] = json.dumps([{**pull, **changes}])
                result = self.cli("check")
                self.assertEqual(result.returncode, 0, result.stderr)
                lines = result.stdout.splitlines()
                self.assertEqual(len(lines), 1, result.stdout)
                line, = lines
                prefix, detail = line.split(" ", 1)
                self.assertEqual(prefix, expected)
                observation = json.loads(detail)
                self.assertEqual((observation["head"], observation["base"]), (changes.get("headRefOid", head), head))
                self.assertEqual(observation["read"], "helio pr check --number 20")
                self.assertLessEqual(len(line), 1000)

        self.env["FOLLOWUP_PRS"] = json.dumps([
            {**pull, "headRefName": "owner/work"},
            {**pull, "isCrossRepository": True},
            {**pull, "headRefOid": parent},
            {**pull, "number": 21},
        ])
        result = self.cli("check")
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual([line.split(" ", 1)[0] for line in lines], ["FOLLOWUP_PR_READY", "FOLLOWUP_PR_READY"], result.stdout)

    def test_checkout_only_evidence_never_announces_live(self):
        bins = Path(self.env["PATH"].split(":")[0])
        (bins / "helio").write_text('#!/bin/sh\necho \'{"head":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","active":true,"login_evidence":"observed"}\'\n')
        self.subscribe(3, "903")
        result = self.cli("check")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("FOLLOWUP_LIVE", result.stdout)
        self.assertIn("FOLLOWUP_WARN", result.stdout)


if __name__ == "__main__":
    unittest.main()


class FollowupTextTests(unittest.TestCase):
    """Issue 67 (2026-12-04): the closure notice pasted Helio's raw log comment, markers and hash included."""

    DELIVERY = runpy.run_path(str(Path(__file__).resolve().parent.parent / "scripts/helio_followup_delivery.py"))
    LOG_COMMENT = ("**Issue updated:** The current Capital Peak mapping is intentional; the base was moved to Good.\n"
                   "<!-- helio-issue-log -->\n<!-- helio-issue-operation:67e7ce67a17c37f95edb981f487eb81a038f9ef82f746ed0fdb285b74630fa83 -->")

    def text(self, **current) -> str:
        return self.DELIVERY["text"]("o/r", 67, {"title": "Great Capital Peak bases cannot be automatically selected", **current})

    def test_a_declined_notice_shows_the_reason_as_prose_without_markers_or_labels(self):
        message = self.text(event="FOLLOWUP_DECLINED", reason=self.LOG_COMMENT, state_reason="NOT_PLANNED")
        self.assertEqual(message, "[Issue #67](<https://github.com/o/r/issues/67>), *Great Capital Peak bases cannot be "
                                  "automatically selected*, was closed without a change.\nReason: The current Capital Peak "
                                  "mapping is intentional; the base was moved to Good.")

    def test_each_outcome_reads_as_a_sentence(self):
        self.assertTrue(self.text(event="FOLLOWUP_LIVE").endswith("*, is fixed, and the fix is now live."))
        self.assertTrue(self.text(event="FOLLOWUP_DONE").endswith("*, is resolved."))
        self.assertTrue(self.text(event="FOLLOWUP_DECLINED", reason="", state_reason="DUPLICATE")
                        .endswith("*, was closed as a duplicate."))

    def test_nested_and_attributed_details_never_reach_discord(self):
        cleaned = runpy.run_path(str(Path(__file__).resolve().parent.parent / "scripts/helio_discord_text.py"))["comment_prose"](
            "Mapping is intentional.\n<details open><summary>Sources</summary>\nouter <details>inner secret</details> tail\n"
            "</details>\n<details>unclosed hidden")
        self.assertEqual(cleaned, "Mapping is intentional.")

    def test_a_reason_that_is_only_markers_adds_no_reason_line(self):
        message = self.text(event="FOLLOWUP_DECLINED", reason="<!-- helio-issue-log -->\n<!-- helio-issue-operation:ab", state_reason="NOT_PLANNED")
        self.assertNotIn("Reason", message)
        self.assertNotIn("<!--", message)


class ClosingNoteTests(unittest.TestCase):
    """Gate review 2026-12-04: comment timing let a later reply or an unrelated comment become the closure reason."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        with patch.dict(os.environ, {"DORI_STATE_DIR": self.tmp.name, "HELIO_GITHUB_REPO": "o/r"}):
            self.followups = runpy.run_path(str(SCRIPT), run_name="closing_note")
        self.db = sqlite3.connect(self.state / "issue-updates.sqlite")
        self.addCleanup(self.db.close)
        self.db.execute("""CREATE TABLE operations (id TEXT PRIMARY KEY, repo TEXT, issue INTEGER, before_body TEXT,
            after_body TEXT, change TEXT, written INTEGER DEFAULT 0, commented INTEGER DEFAULT 0, completed INTEGER DEFAULT 0,
            completed_at INTEGER)""")

    def operation(self, key, change, commented=1, completed=1, completed_at=None):
        self.db.execute("INSERT INTO operations VALUES (?,?,?,?,?,?,1,?,?,?)",
                        (key, "o/r", 67, "", "", json.dumps(change), commented, completed, completed_at))
        self.db.commit()

    def test_helios_own_close_uses_its_note_and_waits_while_the_note_is_unposted(self):
        self.operation("a", {"close": "not_planned", "note": "The mapping is intentional."}, commented=0, completed=0)
        self.assertIsNone(self.followups["closing_note"](67, 1000.0))
        self.db.execute("UPDATE operations SET commented=1, completed=1"); self.db.commit()
        self.assertEqual(self.followups["closing_note"](67, 1000.0), "The mapping is intentional.")

    def test_blanked_and_never_applied_operations_are_skipped(self):
        """Gate review round 4: retention blanks old rows (JSON error), and an unapplied close deferred forever."""
        self.db.execute("INSERT INTO operations VALUES ('blank','o/r',67,'','','',1,1,1,50)")
        self.db.execute("INSERT INTO operations VALUES ('unapplied','o/r',67,'','',?,0,0,0,NULL)",
                        (json.dumps({"close": "not_planned", "note": "never posted"}),))
        self.db.commit()
        self.assertEqual(self.followups["closing_note"](67, 1000.0), "")

    def test_a_cancelled_close_never_waits_or_supplies_a_reason(self):
        """Gate review round 5: a close whose note failed and was cancelled (completed=2) deferred the notice forever."""
        self.db.execute("INSERT INTO operations VALUES ('c','o/r',67,'','',?,1,0,2,1100)",
                        (json.dumps({"close": "not_planned", "note": "never posted"}),))
        self.db.commit()
        self.assertEqual(self.followups["closing_note"](67, 1000.0), "")

    def test_a_close_in_github_uses_only_a_note_helio_journaled_soon_after_it(self):
        self.operation("old", {"note": "Earlier unrelated update."}, completed_at=100)
        self.assertEqual(self.followups["closing_note"](67, 1000.0), "")
        self.operation("new", {"note": "Owner closed it: the mapping is intentional."}, completed_at=1200)
        self.assertEqual(self.followups["closing_note"](67, 1000.0), "Owner closed it: the mapping is intentional.")


class CanaryCycleTests(unittest.TestCase):
    """2026-12-08 review: a canary import failure (dotenv missing from the system python) ended the watcher."""

    def test_a_failing_canary_is_reported_once_and_never_stops_the_watcher(self):
        cycle = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/helio-followups.py"))["canary_cycle"]

        def broken():
            raise ModuleNotFoundError("No module named 'dotenv'")
        lines, warning = cycle("", broken)
        self.assertEqual(lines, ["FOLLOWUP_WARN kit canary unavailable: ModuleNotFoundError: No module named 'dotenv'"])
        self.assertEqual(cycle(warning, broken), ([], warning))
        working = {"due": lambda home, project, state: ["FOLLOWUP_KIT_DEFECT_RESOLVED check=beta-launch main=e"]}
        self.assertEqual(cycle(warning, lambda: working), (["FOLLOWUP_KIT_DEFECT_RESOLVED check=beta-launch main=e"], ""))


class RecentChecksTests(unittest.TestCase):
    def test_only_recent_waiting_heads_are_probed_and_only_a_change_reconciles(self):
        monitor = runpy.run_path(str(SCRIPT))["recent_checks"]
        calls, reconciled, schedule = [], [], {}
        status = "IN_PROGRESS"

        def run(argv):
            calls.append(argv[3])
            return json.dumps({"state": "OPEN", "headRefOid": "abc", "mergeable": "MERGEABLE",
                               "statusCheckRollup": [{"name": "tests", "status": status}]})

        def watch(*args, only):
            reconciled.extend(only)
            return []

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            db = sqlite3.connect(state / "issue-updates.sqlite")
            self.addCleanup(db.close)
            db.execute("CREATE TABLE pr_waits(repo,issue,data,updated_at)")
            for number, stage in enumerate(("waiting", "starting", "settled"), 1):
                db.execute("INSERT INTO pr_waits VALUES ('o/r',?,?,1000)", (number, json.dumps(
                    {"handed_at": 1000, "pr": f"pr{number}", "head": "abc", "status": stage})))
            db.commit()
            with patch("runpy.run_path", return_value={"watch": watch, "Issues": lambda *a, **k: None}):
                for clock in (59, 60, 90, 120):
                    monitor(state, "o/r", set(), schedule, 1000 + clock, clock, run)
                self.assertEqual((calls, reconciled), (["pr1", "pr1"], []))
                status = "COMPLETED"
                for clock in (180, 240, 1801):
                    monitor(state, "o/r", set(), schedule, 1000 + clock, clock, run)
                self.assertEqual((len(calls), reconciled, schedule), (4, [1], {}))


class BackgroundUpkeepTests(unittest.TestCase):
    def test_background_tasks_do_not_overlap_and_worktree_marker_is_consumed(self):
        import threading
        M = runpy.run_path(str(SCRIPT))
        tasks = M["BackgroundTasks"]()
        started, release = threading.Event(), threading.Event()
        runs = []
        def work():
            runs.append(1); started.set(); release.wait(5)
        self.assertTrue(tasks.start("upkeep", work))
        self.assertTrue(started.wait(5))
        self.assertFalse(tasks.start("upkeep", work))
        release.set()
        tasks.join("upkeep", timeout=5)
        self.assertEqual(len(runs), 1)
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            marker = state / "worktree-refresh-due"
            marker.write_text('{"requested_at": 100}\n')
            seen = []
            hk = {"refresh_worktrees": lambda st, now, dori, after_merge=False: seen.append((st, after_merge))}
            self.assertTrue(M["consume_worktree_refresh"](hk, state, 200.0))
            self.assertEqual(seen, [(state, True)])
            self.assertFalse(marker.exists())
            self.assertFalse(M["consume_worktree_refresh"](hk, state, 300.0))
            self.assertEqual(seen, [(state, True), (state, False)])
            # A newer marker written atomically during refresh_worktrees must not be unlinked.
            marker.write_text('{"requested_at": 400}\n')
            def write_newer(st, now, dori, after_merge=False):
                tmp_marker = st / ".newer-marker"
                tmp_marker.write_text('{"requested_at": 401}\n')
                os.replace(tmp_marker, st / "worktree-refresh-due")
            self.assertTrue(M["consume_worktree_refresh"]({"refresh_worktrees": write_newer}, state, 405.0))
            self.assertTrue(marker.is_file())
            self.assertIn("401", marker.read_text())
