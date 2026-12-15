"""Every way a managed lane can stop ends in recovery, one owner question, parking or termination (never-stuck plan)."""
import hermetic  # noqa: F401  # must precede anything that reads HOME or PATH
import contextlib
import types
from dataclasses import replace
import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import test_lane_lifecycle as lifecycle

S, P = lifecycle.S, lifecycle.P
C = lifecycle.fixture.C
E = C["E"]
OWNER, TRUSTED = lifecycle.OWNER, "200000000000000002"
HELIO_BOT = "300000000000000003"
AUTH = P["AUTH"]
REQUIREMENTS = "Confirmed requirements\n- Round to whole seconds."


def owner_message(*_):
    return {"payload": {}, "live": {"timestamp": "2100-01-01T00:00:00+00:00"}, "owner": OWNER, "trusted": [], "channel_ok": True,
            "verify_source": lambda *args: OWNER, "Refused": RuntimeError}


def staff_message(author: str = TRUSTED, refusal: str | None = None, sent: str = "2100-01-01T00:00:00+00:00",
                  content: str = "Alright, Great should map to Great. Please make a PR.",
                  replied: str = "For [Issue #7](<https://github.com/o/r/issues/7>), which balance?",
                  replier: str = "300000000000000003"):
    """A live Discord message from a trusted staff member (or one the source check refuses), replying to Helio."""
    def verify(*_args, **_kwargs):
        if refusal:
            raise RuntimeError(refusal)
        return author

    def reader(_message, channel):
        live = {"timestamp": sent, "content": content, "referenced_message": {"content": replied, "author": {"id": replier}}}
        return {"payload": {"channel_id": channel}, "live": live, "owner": OWNER, "trusted": [TRUSTED], "channel_ok": True,
                "is_dm": False, "bot_id": HELIO_BOT, "verify": verify, "verify_source": verify, "Refused": RuntimeError}
    return reader


class NeverStuckTests(lifecycle.LifecycleCase):
    def questions(self, where: str = "1=1") -> list[sqlite3.Row]:
        path = self.custody.store.state / "discord-questions.sqlite"
        if not path.is_file():
            return []  # nothing was ever asked
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.row_factory = sqlite3.Row
            return db.execute(f"SELECT * FROM questions WHERE {where} ORDER BY rowid").fetchall()

    def set_question(self, qid: str, **fields) -> None:
        with contextlib.closing(sqlite3.connect(self.custody.store.state / "discord-questions.sqlite")) as db:
            db.execute("UPDATE questions SET " + ",".join(f"{key}=?" for key in fields) + " WHERE id=?", (*fields.values(), qid))
            db.commit()

    def tap(self, option: str) -> str:
        """The owner taps a button: an interaction id, not a human message, carries the answer."""
        qid = self.wait().data["escalation"]["question"]
        self.set_question(qid, status="answered", answer_author=OWNER, answer_text=option, answer_source="component",
                          answer_id="1300000000000000000", answer_role="OWNER")
        return qid

    def decide(self, qid: str, *extra: str, discord=None) -> tuple[int, str]:
        return self.helio("pr", "phase", "decide", "--issue", "7", "--question", qid, *extra, discord=discord)

    def handed_off(self) -> None:
        self.assertEqual(self.hand_off(self.custody.submit())[0], 0)

    def worker_round(self, generation: int) -> None:
        """The woken worker starts its exact phase goal, submits again and hands off."""
        self.custody.start_goal()
        code, line = self.hand_off(self.custody.submit(), generation)
        self.assertEqual(code, 0, line)

    # S1: requirements change after handoff

    def test_an_owner_sourced_change_after_handoff_reworks_the_same_pr_and_binds_the_new_scope(self):
        self.handed_off()
        self.answered_question("q1")
        self.edit_issue(REQUIREMENTS, "Owner answered: whole seconds.", "--question", "q1")
        self.set_question("q1", status="done")  # the lead acknowledges the applied answer
        self.custody.poll(1)
        wait = self.wait()
        self.assertEqual((wait.generation, wait.data["intent"]["kind"], bool(wait.data["rescope"])), (2, "wake", True))
        self.assertTrue(any("Requirements changed after handoff: Owner answered" in item["detail"] for item in wait.data["notices"]))
        self.worker_round(2)
        self.assertEqual((self.wait().data["scope"], self.wait().data["rescope"]),
                         (lifecycle.FORMAT["digest"](REQUIREMENTS), None))

    def test_a_trusted_users_change_after_handoff_reworks_the_pr_without_asking_the_owner(self):
        """Issue 68 (2026-12-06): the owner wants PR revisions from the owner or trusted staff to just happen."""
        with patch.dict(os.environ, {"DORI_DISCORD_TRUSTED_IDS": TRUSTED}):
            self.handed_off()
            self.answered_question("q1", author=TRUSTED)
            self.edit_issue(REQUIREMENTS, "Staff asked: make the command a mention.", "--question", "q1")
            self.set_question("q1", status="done")  # the lead acknowledges the applied answer
            # A later label-only write records no source; it must not hide the trusted one.
            self.assertEqual(self.issue_command("update", "--issue", "7", "--labels", "bug", "confirmed")[0], 0)
            self.custody.poll(1)
        wait = self.wait()
        self.assertEqual((wait.generation, wait.data["intent"]["kind"], bool(wait.data["rescope"])), (2, "wake", True))
        self.assertIsNone(wait.data.get("escalation"))
        self.assertEqual(self.questions("lane='custody-issue7'"), [])

    def test_a_later_change_during_an_authorized_rework_needs_its_own_source(self):
        with patch.dict(os.environ, {"DORI_DISCORD_TRUSTED_IDS": TRUSTED}):
            self.handed_off()
            self.answered_question("q1", author=TRUSTED)
            self.edit_issue(REQUIREMENTS, "Staff asked: whole seconds.", "--question", "q1")
            self.set_question("q1", status="done")
            self.custody.poll(1)
            self.assertEqual(self.wait().generation, 2)
            self.edit_issue(REQUIREMENTS + "\n- Also log it.", "Someone else asked to log it.", "--unsourced")
            self.custody.poll(2)
        wait = self.wait()
        self.assertEqual((wait.generation, wait.data["escalation"]["kind"]), (2, "scope-authority"))

    def test_an_outside_edit_back_to_an_earlier_sourced_text_does_not_borrow_its_source(self):
        original = self.custody.store.get(7)["body"]
        self.answered_question("q1")
        self.edit_issue(REQUIREMENTS, "Owner answered: whole seconds.", "--question", "q1")  # before the handoff
        self.set_question("q1", status="done")
        self.edit_issue(original, "Back to the original requirements.")
        self.handed_off()
        self.custody.publication.github.issue["body"] = REQUIREMENTS  # someone edits GitHub directly
        self.custody.poll(1)
        wait = self.wait()
        self.assertEqual(wait.generation, 1)
        self.assertTrue(any("edited outside Helio" in item["detail"] for item in wait.data["notices"]))

    def test_the_source_guard_protects_the_current_requirements_not_the_handed_off_ones(self):
        with patch.dict(os.environ, {"DORI_DISCORD_TRUSTED_IDS": TRUSTED}):
            self.handed_off()
            original = self.custody.store.get(7)["body"]
            self.answered_question("q1", author=TRUSTED)
            self.edit_issue(REQUIREMENTS, "Staff asked: whole seconds.", "--question", "q1")
        files = self.custody.store.state.parent
        for body, expected in ((original, 2), (REQUIREMENTS, 0)):  # reverting the trusted change needs a source
            (files / "body.md").write_text(body)
            with self.subTest(body=body), contextlib.redirect_stderr(io.StringIO()):
                code, _ = self.issue_command("update", "--issue", "7", "--body-file", str(files / "body.md"),
                                             "--adopt", lifecycle.DIGEST(self.custody.store.get(7)["body"]))
                self.assertEqual(code, expected)

    def test_a_goal_created_from_a_brief_issued_before_this_release_still_starts_its_phase(self):
        self.handed_off()
        S["save"](self.custody.store, replace(self.wait(), data={**self.wait().data, "started_session": None}))
        with self.custody.checkpoint.open("a") as output:
            output.write(json.dumps({"type": "message", "message": {"role": "toolResult", "toolName": "create_goal",
                "isError": False, "details": {"goal": {"threadId": self.custody.session, "status": "active",
                                                       "objective": P["legacy_objective"](self.wait())}}}}) + "\n")
        self.lane(status="working")
        wait = self.wait()
        S["save"](self.custody.store, replace(wait, data={**wait.data, "intent": {"kind": "wake", "generation": 1,
                                                                               "observation": "resumed"}}))
        code, line = self.helio("pr", "phase", "start", "--issue", "7", "--generation", "1")
        self.assertEqual((code, line.split()[0]), (0, "PHASE_STARTED"), line)

    def test_a_change_from_a_user_no_longer_trusted_asks_the_owner_and_include_reworks_the_pr(self):
        with patch.dict(os.environ, {"DORI_DISCORD_TRUSTED_IDS": TRUSTED}):
            self.handed_off()
            self.answered_question("q1", author=TRUSTED)
            self.edit_issue(REQUIREMENTS, "Staff answered: whole seconds.", "--question", "q1")
        self.custody.poll(1)  # trust was revoked before the controller acted on the change
        escalation = self.wait().data["escalation"]
        self.assertEqual((escalation["kind"], self.wait().generation), ("scope-authority", 1))
        [row] = self.questions("lane='custody-issue7'")
        self.assertEqual((row["audience"], row["status"]), ("owner", "send_failed"))
        self.set_question("q1", status="done")  # the lead acknowledges the staff answer it recorded
        qid = self.tap("Include the new requirements in this PR")
        code, line = self.decide(qid)
        self.assertEqual(code, 0, line)
        self.assertEqual(self.questions("lane='custody-issue7'")[0]["status"], "done")
        self.custody.poll(2)
        self.assertEqual((self.wait().generation, bool(self.wait().data["rescope"])), (2, True))

    def test_leaving_new_requirements_for_a_related_issue_keeps_the_pr_and_grants_creation_only(self):
        self.handed_off()
        original = self.custody.store.get(7)["body"]
        self.edit_issue(REQUIREMENTS, "Someone added a requirement.", "--unsourced")
        self.custody.poll(1)
        qid = self.tap("Leave them for a related issue")
        files = self.custody.store.state.parent
        (files / "related.md").write_text("- Round to whole seconds.")
        (files / "restored.md").write_text(lifecycle.fixture.publication.M["split"](original)[0])
        code, line = self.decide(qid, "--title", "Round waits", "--body-file", str(files / "related.md"),
                                 "--restored-body-file", str(files / "restored.md"))
        self.assertEqual(code, 0, line)
        [(number, created)] = self.custody.publication.github.created.items()
        self.assertIn("Related to [Issue #7](https://github.com/o/r/issues/7)", created["body"])
        self.assertIn("<!-- helio-related:", created["body"])
        self.assertEqual(self.custody.publication.github.issue["state"], "OPEN")
        self.custody.poll(2)
        self.assertEqual((self.wait().generation, self.wait().data["blocked"], self.wait().data["stop"]), (1, None, None))
        grant = self.plan["WORK"]["grant"](hashlib.sha256(
            json.dumps(["o/r", 7, qid, "Leave them for a related issue"]).encode()).hexdigest()[:32])
        self.assertEqual((grant["permissions"], grant["target_issue"]), (("create",), number))
        code, line = self.helio("work", "start", "--issue", str(number), "--grant", grant["id"])
        self.assertEqual(code, 1)
        self.assertIn("does not authorize implementation", line)

    # S2: the PR branch moved outside the phase

    def test_a_moved_branch_gets_one_reverify_round_bound_to_the_new_head(self):
        self.handed_off()
        self.custody.auto.write("value.py", "def value():\n    return 2  # owner tweak\n")
        self.custody.auto.commit()
        self.custody.auto.git("push", "origin", "HEAD:helio/autofix-7")
        moved = self.custody.head = self.custody.auto.git("rev-parse", "HEAD")
        self.custody.poll(1)
        wait = self.wait()
        self.assertEqual((wait.generation, wait.data["intent"]["expected_head"]), (2, moved))
        lane = json.loads(self.custody.lane_path.read_text())
        code, line = self.helio("pr", "phase", "authorize", "--lane", "issue7-regression", "--effect", "wake",
                                "--lane-revision", str(lane["revision"]))
        self.assertEqual((code, line.split()[0]), (0, "PHASE_AUTHORIZED"))
        self.worker_round(2)
        self.assertEqual(self.wait().data["head"], moved)

    def test_a_lead_answer_during_the_reverify_round_keeps_the_round_bound_to_the_moved_head(self):
        """Issue 68 (2026-12-07): the worker of a moved-branch round asked which instruction governed; the lead's
        answer started a generation without the moved head, and the next poll took it for a second move of the same
        head and asked the owner (repair-exhausted) although no round had finished."""
        self.handed_off()
        self.custody.auto.write("value.py", "def value():\n    return 2  # owner tweak\n")
        self.custody.auto.commit()
        self.custody.auto.git("push", "origin", "HEAD:helio/autofix-7")
        moved = self.custody.head = self.custody.auto.git("rev-parse", "HEAD")
        self.custody.poll(1)
        code, line = self.helio("work", "block", "--issue", "7", "--kind", "clarification",
                                "--reason", "which instruction governs the new commit?")
        self.assertEqual(code, 0, line)
        code, line = self.helio("work", "unblock", "--issue", "7", "--lead", "--reason", "the owner's commit governs")
        self.assertEqual(code, 0, line)
        self.custody.poll(2)
        wait = self.wait()
        self.assertIsNone((wait.data.get("escalation") or {}).get("kind"), wait.data.get("escalation"))
        self.assertEqual(wait.data["intent"].get("expected_head"), moved)

    # S4: repairs that do not change the observation

    def test_a_repair_that_changes_nothing_gets_one_retry_then_one_owner_question(self):
        self.handed_off()
        self.custody.mode = "assertion"
        self.custody.poll(1)
        self.assertEqual(self.wait().generation, 2)
        self.worker_round(2)
        self.custody.poll(2)
        wait = self.wait()
        self.assertEqual(wait.generation, 3)
        self.assertTrue(any("diagnose the cause first" in item["detail"] for item in wait.data["notices"]))
        self.worker_round(3)
        self.custody.poll(3)
        self.assertEqual((self.wait().generation, self.wait().data["escalation"]["kind"]), (3, "repair-exhausted"))
        self.custody.poll(4)
        self.assertEqual(len(self.questions()), 1)
        qid = self.tap("Try once more")
        self.assertEqual(self.decide(qid)[0], 0)
        self.assertEqual((self.wait().generation, self.wait().data["blocked"]), (3, None))
        self.custody.poll(5)  # the controller delivers the approved round through its own repair dispatch
        self.assertEqual((self.wait().generation, self.wait().data["intent"]["kind"]), (4, "wake"))
        self.worker_round(4)  # the one approved round also changes nothing: ask again, no fifth round
        self.custody.poll(6)
        self.assertEqual((self.wait().generation, self.wait().data["escalation"]["kind"]), (4, "repair-exhausted"))

    def test_the_lead_takes_one_more_round_itself_before_the_owner_decides(self):
        """Issue 68 (2026-12-07): an exhausted repair waited on the owner's tap although the lead had diagnosed it."""
        self.handed_off()
        self.custody.mode = "assertion"
        for round_ in (1, 2, 3):
            self.custody.poll(round_)
            if round_ < 3:
                self.worker_round(round_ + 1)
        self.custody.poll(4)
        (qid,) = [row["id"] for row in self.questions()]
        code, line = self.helio("work", "unblock", "--issue", "7", "--lead", "--reason", "fixture fixed; retry")
        self.assertEqual(code, 0, line)
        self.assertIn("by=lead-retry", line)
        self.assertNotEqual(self.questions(f"id='{qid}'")[0]["status"], "awaiting_answer")  # the owner cannot also apply it
        self.custody.poll(5)
        self.assertEqual((self.wait().generation, self.wait().data["escalation"]), (4, None))
        self.worker_round(4)  # the lead's round changes nothing either: now only the owner decides
        self.custody.poll(6)
        self.assertEqual(self.wait().data["escalation"]["kind"], "repair-exhausted")
        code, line = self.helio("work", "unblock", "--issue", "7", "--lead", "--reason", "again")
        self.assertEqual(code, 1, line)
        self.assertIn("already retried", line)

    def test_a_wake_that_lost_the_moved_head_keeps_the_round_instead_of_asking_the_owner(self):
        """Issue 68 (2026-12-07), the live record: a wake written by an answer (or a retry) before the worker finished
        the moved-branch round had no expected head and an empty pending, so every poll asked the owner again and
        neither the lead's nor the owner's "Try once more" released anything."""
        self.handed_off()
        self.custody.auto.write("value.py", "def value():\n    return 2  # owner tweak\n")
        self.custody.auto.commit()
        self.custody.auto.git("push", "origin", "HEAD:helio/autofix-7")
        moved = self.custody.head = self.custody.auto.git("rev-parse", "HEAD")
        self.custody.poll(1)
        wait = self.wait()
        S["save"](self.custody.store, replace(wait, generation=wait.generation + 1, data={
            **wait.data, "pending": None, "intent": {"kind": "wake", "observation": "blocker cleared: lead answer",
                                                      "generation": wait.generation + 1}}))
        self.custody.poll(2)
        wait = self.wait()
        self.assertIsNone(wait.data.get("escalation"))
        self.assertEqual(wait.data["intent"].get("expected_head"), moved)

    # S5: worker startup failures

    def test_three_failed_starts_ask_the_owner_and_try_again_resets_them(self):
        self.handed_off()
        self.custody.mode = "assertion"
        self.custody.poll(1)
        for index, minute in enumerate((10, 20, 30)):
            self.lane(status="hibernated", launchState="failed", launchError="pane creation failed",
                      revision=100 + index)
            self.custody.poll(minute)
        wait = self.wait()
        self.assertEqual((len(wait.data["startup_failures"]), wait.data["escalation"]["kind"]), (3, "startup-failed"))
        qid = self.tap("Try again")
        self.assertEqual(self.decide(qid)[0], 0)
        self.assertEqual(self.wait().data["startup_failures"], [])

    # S6: PR closed without merge

    def test_a_closed_pr_is_reopened_only_on_the_owners_answer(self):
        self.handed_off()
        self.custody.pr_state = "CLOSED"
        self.custody.poll(1)
        self.assertEqual((self.wait().data["escalation"]["kind"], self.custody.reopened), ("pr-closed", []))
        qid = self.tap("Reopen the PR and continue")
        code, line = self.decide(qid)
        self.assertEqual(code, 0, line)
        self.assertEqual((self.custody.reopened, self.wait().data["blocked"]), ([lifecycle.fixture.publication.URL], None))
        self.custody.poll(2)
        self.assertIsNone(self.wait().data.get("escalation"))

    def test_stop_this_work_abandons_the_lane_and_ends_custody(self):
        self.handed_off()
        self.custody.pr_state = "CLOSED"
        self.custody.poll(1)
        qid = self.tap("Stop this work")
        self.assertEqual(self.decide(qid)[0], 0)
        lane = json.loads(self.custody.lane_path.read_text())
        self.assertTrue(lane["receipt"]["abandoned"])
        self.custody.poll(2)
        self.assertTrue(self.wait().data["terminal"])

    # S7: issue closed, authority lost

    def test_a_closed_issue_continues_only_in_a_linked_follow_up_with_a_durable_grant(self):
        self.handed_off()
        self.custody.publication.github.issue["state"] = "CLOSED"
        self.custody.poll(1)
        self.assertEqual(self.wait().data["escalation"]["kind"], "issue-closed")
        qid = self.tap("Continue under a linked follow-up issue")
        files = self.custody.store.state.parent
        (files / "rest.md").write_text("- Finish rounding the confirmation wait.")
        launches = []
        with patch.dict(self.plan["LANE"], {"start": lambda task, project: launches.append(task) or ("issue50-x", "STARTUP_OK")}):
            code, line = self.decide(qid, "--title", "Finish rounding", "--body-file", str(files / "rest.md"), "--labels", "bug")
        self.assertEqual(code, 0, line)
        [(number, created)] = self.custody.publication.github.created.items()
        self.assertIn("<!-- helio-followup:", created["body"])
        self.assertEqual([task.issue for task in launches], [number])
        self.assertTrue(self.wait().data["terminal"])
        self.assertEqual(self.custody.publication.github.issue["state"], "CLOSED")
        grant = self.plan["WORK"]["available"]("o/r", number, datetime.datetime.now(datetime.timezone.utc), include_used=True)
        self.assertEqual(grant.channel, "grant")
        for row in self.questions():  # question cleanup and retention cannot remove the authority
            with contextlib.closing(sqlite3.connect(self.custody.store.state / "discord-questions.sqlite")) as db:
                db.execute("DELETE FROM questions WHERE id=?", (row["id"],))
                db.commit()
        AUTH["verify"]({"channel": "grant", "message": grant.message, "author": OWNER, "source_hash": grant.source_hash})

    def test_lost_authority_is_a_bounded_stop_that_reaches_the_lead_then_the_owner(self):
        self.handed_off()
        with patch.dict(os.environ, {"HELIO_AUTOFIX": "off"}):
            self.custody.poll(1)
            self.assertEqual(self.wait().data["stop"]["kind"], "authority")
            self.custody.poll(32)
            self.assertTrue(any(item["detail"].startswith("Stopped 31 min") for item in self.wait().data["notices"]))
            self.custody.poll(92)
        escalation = self.wait().data["escalation"]
        self.assertEqual((escalation["kind"], escalation["options"]), ("authority", ["Stop this work", "Park it"]))

    # S10: a worker blocked on its own question

    def test_a_worker_question_moves_to_the_custody_lane_so_the_slot_is_released_and_the_answer_wakes_it(self):
        self.lane(pane="w1:p2", launchState="started")
        self.helio("work", "block", "--issue", "7", "--reason", "awaiting answer", "--question", "q1")
        with contextlib.closing(self.questions_db()) as db:
            db.execute("INSERT INTO questions (id,fingerprint,lane,audience,recipient,question,status,updated) "
                       "VALUES ('q1','q1','issue7-regression','owner',?,'Round?','awaiting_answer',1)", (OWNER,))
            db.commit()
        calls = self.native_dori(idle_session=True)
        self.custody.poll(5, self.dori)
        self.assertEqual(self.questions("id='q1'")[0]["lane"], "custody-issue7")
        self.assertEqual(json.loads(self.custody.lane_path.read_text())["status"], "hibernated")
        self.assertEqual([argv[:2] for argv in calls], [["dori", "reclaim"], ["dori", "reclaim"]])
        self.custody.poll(96, self.dori)  # the transferred question is the custody decision; none is added
        self.assertEqual([row["id"] for row in self.questions()], ["q1"])
        self.set_question("q1", status="answered", answer_author=OWNER, answer_text="Whole seconds")
        code, line = self.decide("q1")
        self.assertEqual(code, 0, line)
        self.assertIn("transition=worker-unblock", line)
        wait = self.wait()
        self.assertEqual((wait.generation, wait.data["intent"]["kind"], wait.data["blocked"]), (2, "wake", None))

    def questions_db(self) -> sqlite3.Connection:
        questions = lifecycle.runpy.run_path(str(lifecycle.ROOT / "scripts/helio-questions.py"))
        questions["db_connect"].__globals__["STATE"] = self.custody.store.state
        return questions["db_connect"]()

    # S11: a worker that makes no progress

    def worker_quiet(self, continuations: int) -> None:
        self.lane(pane="w1:p2", launchState="started", status="working")
        with self.custody.checkpoint.open("a") as output:
            for _ in range(continuations):
                output.write(json.dumps({"type": "custom_message", "customType": "goal-continuation"}) + "\n")
        self.custody.poll(0)
        self.custody.poll(31)

    def test_a_silent_worker_reaches_the_lead_at_30_and_the_owner_at_90_minutes_whatever_its_wakes(self):
        for continuations in (0, 2):
            with self.subTest(continuations=continuations):
                self.setUp()
                self.worker_quiet(continuations)
                self.assertTrue(any("made no change for 31 min" in item["detail"] for item in self.wait().data["notices"]))
                self.custody.poll(91)
                wait = self.wait()
                self.assertEqual((wait.data["blocked"]["kind"], wait.data["escalation"]["kind"]), ("no-progress", "no-progress"))
                self.assertEqual(wait.data["escalation"]["options"][0], "Try again")
                code, line = self.helio("work", "unblock", "--issue", "7", "--lead", "--reason", "looked at it")
                self.assertEqual(code, 1)
                self.assertIn("owner was already asked", line)

    def test_a_busy_worker_is_stopped_only_by_the_owners_decision(self):
        self.custody.safe_release = False
        self.worker_quiet(0)
        self.custody.poll(91)
        escalation = self.wait().data["escalation"]
        self.assertEqual(escalation["options"][0], E["BUSY"])
        qid = self.tap(E["BUSY"])
        code, line = self.decide(qid)
        self.assertEqual(code, 0, line)
        wait = self.wait()
        self.assertEqual((json.loads(self.custody.lane_path.read_text())["status"], wait.generation, wait.data["intent"]["kind"]),
                         ("hibernated", 2, "wake"))

    def test_a_repair_after_the_lane_closed_starts_a_new_generation(self):
        """PR #27 (2026-11-13): a completed, closed lane kept intent 'complete' and every later repair silently stalled."""
        self.handed_off()
        self.custody.mode = "pass"
        self.custody.poll(1)
        self.assertEqual(self.wait().data["intent"]["kind"], "complete")
        lane = json.loads(self.custody.lane_path.read_text())
        lane.update(status="closed", closedAt="2026-11-12T09:28:03Z", revision=lane["revision"] + 1)
        self.custody.lane_path.write_text(json.dumps(lane))
        self.custody.poll(2)
        self.custody.mode = "assertion"
        self.custody.poll(3)
        self.custody.poll(4)  # a repeated tick must not start a second generation
        wait = self.wait()
        self.assertEqual((wait.generation, wait.data["intent"]["kind"]), (2, "wake"))
        self.assertEqual(json.loads(self.custody.lane_path.read_text())["status"], "working")
        self.assertNotIn("dispatch did not start", (wait.data["stop"] or {}).get("detail", ""))

    def test_a_stall_inside_helio_reports_one_incident_and_never_asks_the_owner(self):
        self.handed_off()
        wait = self.wait()
        stop = {"kind": "stalled", "detail": E["INTERNAL_STALL"] + ": dispatch did not start", "since": 1_700_000_000.0,
                "lead_at": None, "owner_at": None}
        wait = S["save"](self.custody.store, replace(wait, data={**wait.data, "stop": stop, "progress_key": E["progress_key"](wait)}))
        wait = E["clock"](self.custody.store, wait, ("stalled", stop["detail"]), 1_700_000_000.0 + 91 * 60)
        self.assertIsNone((wait.data.get("escalation") or {}).get("question"))
        self.assertEqual(self.questions(), [])
        self.assertEqual(sum(item["detail"].startswith("Owner-only incident") for item in wait.data["notices"]), 1)

    def test_the_lead_clears_a_stop_clock_stall_that_has_no_blocker(self):
        """PR #27: the stall lived in `stop`, and `--lead` only looked at `blocked`, so the documented command refused."""
        self.handed_off()
        self.custody.pr_state = "UNKNOWN"
        self.custody.poll(1)
        self.custody.poll(32)
        self.assertEqual((self.wait().data["stop"]["kind"], self.wait().data.get("blocked")), ("stalled", None))
        code, line = self.helio("work", "unblock", "--issue", "7", "--lead", "--reason", "diagnosed GitHub readiness")
        self.assertEqual(code, 0, line)
        self.assertIn("WORK_UNBLOCKED issue=7 by=lead", line)
        self.assertIsNone(self.wait().data["stop"])

    def test_a_new_request_for_a_task_in_custody_joins_it_instead_of_looping(self):
        """PR #27: `work start` refused as a different source and told the lead to rerun a command that failed the same way."""
        self.handed_off()
        code, line = self.helio("work", "start", "--issue", "7", "--from-authorization")
        self.assertEqual(code, 0, line)
        self.assertIn("WORK_IN_CUSTODY issue=7", line)
        self.assertNotIn("--from-authorization", line)

    def test_a_fresh_request_joining_custody_keeps_the_lane_binding_and_access_follows_it(self):
        """Gate review 2026-11-13: re-pointing custody's source broke the lane binding on the next tick."""
        self.handed_off()
        S, P = self.plan["PR_RECOVERY_CLI"]["S"], self.plan["PR_RECOVERY_CLI"]["P"]
        original = "discord:1500000000000000000:1400000000000000000"
        S["save"](self.custody.store, replace(self.wait(), data={**self.wait().data, "route": "work", "authority": None,
                                                                 "source": original}))
        lane = json.loads(self.custody.lane_path.read_text())
        self.custody.lane_path.write_text(json.dumps({**lane, "source": original}))
        fresh = types.SimpleNamespace(channel="1500000000000000000", message="1400000000000000001", author=OWNER,
                                      source_hash="h", holds=(), blocked=None)
        self.plan["join_custody"](self.custody.store, self.wait(), fresh, None)
        wait = self.wait()
        self.assertEqual((wait.data["source"], wait.data["request_source"]),
                         (original, "discord:1500000000000000000:1400000000000000001"))
        P["lane"](self.custody.store, wait)  # the lane keeps the source that launched it
        verified = []
        with unittest.mock.patch.dict(P["WORK"], {"available": lambda *a, **k: fresh}), \
                unittest.mock.patch.dict(P["AUTH"], {"verify": verified.append, "require_unheld": lambda *a: None}):
            P["access"](self.custody.store, wait, self.custody.run)
        self.assertEqual(verified[0]["message"], "1400000000000000001")

    def test_a_worker_clarification_is_answered_by_the_lead_and_reaches_the_worker(self):
        """Issue #28 (2026-11-13): two instructions conflicted, the worker blocked without a question, and nobody but the
        owner could clear it. A clarification is answered by the lead and wakes the worker with the answer."""
        self.handed_off()
        wait = self.wait()
        S["save"](self.custody.store, replace(wait, data={**wait.data, "acknowledgment": None}))
        code, line = self.helio("work", "block", "--issue", "7", "--kind", "clarification",
                                "--reason", "a prose-only change: which test proves it?")
        self.assertEqual(code, 0, line)
        self.assertIn("WORK_CLARIFY issue=7", line)
        self.assertEqual(self.wait().data["blocked"]["need"], "clarification")
        code, line = self.helio("work", "unblock", "--issue", "7", "--lead", "--reason", "verify the rendered output; no prose test")
        self.assertEqual(code, 0, line)
        self.assertIn("by=lead-answer", line)
        wait = self.wait()
        self.assertIsNone(wait.data["blocked"])
        # Delivered, not just recorded: a new generation whose wake brief carries the answer, even for a live worker.
        self.assertGreater(wait.generation, 1)
        self.assertIn("lead answer: verify the rendered output", wait.data["intent"]["observation"])

    def test_a_worker_superseded_by_a_lead_answer_can_finish_and_is_resumed_with_the_answer(self):
        """Issue 68 (2026-12-06): the lead answered a live worker's post-submit blocker, which started a new generation
        while the worker's goal was bound to the old one. Every later phase check was refused, so the goal could never
        finish, the session never went idle and the controller never resumed it (five hours)."""
        self.handed_off()
        wait = self.wait()
        wait = S["notice"](wait, "repair", "Obsolete layout A", 1)
        S["save"](self.custody.store, replace(wait, data={**wait.data, "acknowledgment": None}))
        self.helio("work", "block", "--issue", "7", "--kind", "clarification", "--reason", "Discord verification failed")
        self.assertEqual(self.helio("pr", "phase", "check", "--issue", "7", "--generation", "1")[1].split()[0], "PHASE_BLOCKED")
        code, line = self.helio("work", "unblock", "--issue", "7", "--lead", "--reason", "Discord is back; submit again")
        self.assertEqual((code, self.wait().generation), (0, 2), line)
        code, line = self.helio("pr", "phase", "check", "--issue", "7", "--generation", "1")
        self.assertEqual((code, line.split()[0]), (0, "PHASE_SUPERSEDED"))
        self.assertIn("PHASE_SUPERSEDED", P["objective"](replace(wait, generation=1)))  # a finish its goal accepts
        code, line = self.hand_off(self.custody.verification, 1)
        self.assertNotEqual(code, 0)
        self.assertIn("superseded by generation 2", line)
        self.assertNotEqual(self.helio("pr", "phase", "check", "--issue", "7", "--generation", "3")[0], 0)
        # The finished worker's idle session is released and resumed with a brief that carries the answer and says how
        # to retire the earlier phase goal instead of reporting it as a startup conflict.
        self.lane(pane="w1:p2", launchState="started", status="working")
        self.custody.poll(1)
        lane = json.loads(self.custody.lane_path.read_text())
        self.assertEqual((lane["status"], lane["phase"]["generation"]), ("working", 2))
        brief = (self.custody.store.state / "helio-briefs/issue7-regression-phase-2.md").read_text()
        self.assertIn("Discord is back; submit again", brief)
        self.assertNotIn("Obsolete layout A", brief)
        self.assertIn("PHASE_SUPERSEDED", brief)
        # A workspace stop before the resumed worker acknowledged its phase: its terminal is gone, so it is resumed again
        # instead of waiting forever for an acknowledgment from a closed terminal.
        self.custody.poll(2)
        self.assertEqual(json.loads(self.custody.lane_path.read_text())["revision"], lane["revision"])  # still starting
        self.custody.terminal_gone = True
        self.custody.poll(3)
        resumed = json.loads(self.custody.lane_path.read_text())
        self.assertEqual((resumed["status"], resumed["pane"], resumed["revision"]), ("working", "fixture:worker", lane["revision"] + 2))

    def test_a_worker_decision_is_never_cleared_by_the_lead(self):
        self.handed_off()
        wait = self.wait()
        S["save"](self.custody.store, replace(wait, data={**wait.data, "acknowledgment": None}))
        code, line = self.helio("work", "block", "--issue", "7", "--kind", "decision", "--reason", "keep or drop the old command?")
        self.assertIn("next=", line)
        code, line = self.helio("work", "unblock", "--issue", "7", "--lead", "--reason", "drop it")
        self.assertEqual(code, 1, line)
        self.assertIsNotNone(self.wait().data["blocked"])

    def test_the_lead_clears_a_diagnosed_stall_but_never_a_worker_blocker(self):
        self.helio("work", "block", "--issue", "7", "--reason", "needs a product decision")
        self.custody.poll(0)
        self.custody.poll(91)
        wait = self.wait()
        self.assertNotEqual(wait.data["blocked"]["stage"], "controller")  # the worker's own blocker is kept
        self.assertEqual(wait.data["escalation"]["kind"], "worker-blocked")
        code, line = self.helio("work", "unblock", "--issue", "7", "--lead", "--reason", "diagnosed")
        self.assertEqual(code, 1)
        self.assertIn("this one needs its answer", line)
        qid = self.tap("Unblock and continue")
        self.assertEqual(self.decide(qid)[0], 0)
        self.assertIsNone(self.wait().data["blocked"])

    # Blocker kinds (owner decision 2026-12-04, after issue 67): the kind names who clears it.

    def unacknowledged(self) -> None:
        """A phase that handed off once and is back with its worker, so a new blocker is recorded."""
        self.handed_off()
        wait = self.wait()
        S["save"](self.custody.store, replace(wait, data={**wait.data, "acknowledgment": None}))

    def environment_blocker(self) -> None:
        self.unacknowledged()
        code, line = self.helio("work", "block", "--issue", "7", "--kind", "environment",
                                "--reason", "proof interpreter lacks interactions.py 6.0 pinned by main")
        self.assertEqual(code, 0, line)
        self.assertIn("kind=environment", line)
        self.assertEqual(self.wait().data["blocked"]["need"], "environment")

    def test_an_environment_blocker_reaches_the_owner_only_as_one_incident_never_a_question(self):
        """Issue 67: a stale shared interpreter became an owner question; the lead had already repaired it."""
        self.environment_blocker()
        self.custody.poll(0)
        self.custody.poll(31)
        self.assertTrue(any("helio work unblock --lead" in item["detail"] for item in self.wait().data["notices"]
                            if item["detail"].startswith("Stopped")))
        self.custody.poll(91)
        self.custody.poll(200)
        wait = self.wait()
        self.assertEqual(self.questions(), [])
        self.assertIsNone((wait.data.get("escalation") or {}).get("question"))
        self.assertEqual(sum(item["detail"].startswith("Owner-only incident (environment)") for item in wait.data["notices"]), 1)

    def test_the_lead_clears_an_environment_blocker_only_after_its_re_check_passes(self):
        self.environment_blocker()
        failing = {"environment_check": unittest.mock.Mock(side_effect=self.plan["VERIFICATION"]["Refused"](
            "1 test module(s) still fail to import: No module named 'discord'"))}
        with patch.dict(os.environ, {"HELIO_PROJECT": str(self.custody.store.state)}), \
                patch.dict(self.plan["VERIFICATION"], failing):
            code, line = self.helio("work", "unblock", "--issue", "7", "--lead", "--reason", "installed interactions.py 6.0")
        self.assertEqual(code, 1, line)
        self.assertIn("re-check failed", line)
        self.assertIsNotNone(self.wait().data["blocked"])
        generation = self.wait().generation
        passing = {"environment_check": lambda project, revision, probe=None: "revision=abc imports=ok"}
        with patch.dict(os.environ, {"HELIO_PROJECT": str(self.custody.store.state)}), \
                patch.dict(self.plan["VERIFICATION"], passing):
            code, line = self.helio("work", "unblock", "--issue", "7", "--lead", "--reason", "synced the requirements")
        self.assertEqual(code, 0, line)
        self.assertIn("by=lead-repair", line)
        wait = self.wait()
        self.assertIsNone(wait.data["blocked"])
        self.assertGreater(wait.generation, generation)  # the worker wakes with the repair in its brief
        self.assertIn("lead repair: synced the requirements (re-check: revision=abc imports=ok)",
                      wait.data["intent"]["observation"])

    def test_an_authority_blocker_asks_the_owner_at_once(self):
        self.unacknowledged()
        code, line = self.helio("work", "block", "--issue", "7", "--kind", "authority", "--reason", "the fix must edit main.py")
        self.assertEqual(code, 0, line)
        self.assertIn("kind=authority", line)
        self.custody.poll(0)
        escalation = self.wait().data["escalation"]
        self.assertEqual((escalation["kind"], escalation["options"][0]), ("worker-blocked", "Unblock and continue"))
        self.assertTrue(escalation["detail"].startswith("Needs your authority"))
        self.assertEqual(len(self.questions("lane='custody-issue7'")), 1)
        code, line = self.helio("work", "unblock", "--issue", "7", "--lead", "--reason", "fine by me")
        self.assertEqual(code, 1, line)  # never the lead's to allow

    def test_closing_the_issue_before_any_pr_stops_the_work_instead_of_waiting_on_the_owner(self):
        """Issue 67: closed as not planned while its blocked worker had no PR; custody still parked it on the owner."""
        # Given: a blocked worker with no PR whose decision already reached the owner
        self.assertIsNone(self.wait().data["pr"])
        code, line = self.helio("work", "block", "--issue", "7", "--kind", "authority", "--reason", "the fix must edit main.py")
        self.assertEqual(code, 0, line)
        self.custody.poll(0)
        asked = self.wait().data["escalation"]["question"]

        # When: the issue is closed, with the worker's commits never pushed, and the controller passes again
        self.custody.unpushed = True
        self.custody.publication.github.issue["state"] = "CLOSED"
        self.custody.poll(1)

        # Then: the work stops and nothing is left for the owner to answer
        self.assertTrue(self.wait().data["terminal"])
        self.assertIsNone(self.wait().data.get("escalation"))
        self.assertTrue(json.loads(self.custody.lane_path.read_text())["receipt"]["abandoned"])
        self.assertEqual(self.questions(f"id='{asked}'")[0]["status"], "done")

    def test_a_decision_still_with_staff_reaches_the_owner_only_after_a_day(self):
        """Issue 67: staff answered the balance question with a question back; the lead acknowledged it as unsettled
        and kept the blocker. The decision stays theirs, so the owner is not asked after 90 minutes."""
        self.unacknowledged()
        self.answered_question("q1", author=TRUSTED)
        self.set_question("q1", status="done")  # helio question ack q1 --unsettled
        code, line = self.helio("work", "block", "--issue", "7", "--reason", "Good and Great, or Great only?", "--question", "q1")
        self.assertEqual(code, 0, line)
        for minute in (0, 31, 91, 600):
            self.custody.poll(minute)
        self.assertEqual(self.questions("audience='owner'"), [])
        self.custody.poll(24 * 60 + 1)
        self.assertEqual(len(self.questions("audience='owner'")), 1)

    def test_trusted_staff_settle_a_workers_product_question_with_their_later_message(self):
        """Issue 67: Spyke decided Great-to-Great, but decide accepted only the owner, so the fix waited 3.5 hours."""
        self.unacknowledged()
        self.helio("work", "block", "--issue", "7", "--reason", "Great Peak balance is undecided")
        self.custody.poll(0)
        self.custody.poll(91)  # the owner was asked meanwhile; staff answering first settles it
        owner_question = self.wait().data["escalation"]["question"]
        generation = self.wait().generation
        with patch.dict(os.environ, {"DORI_DISCORD_TRUSTED_IDS": TRUSTED}):
            code, line = self.helio("pr", "phase", "decide", "--issue", "7", "--message", "1578304701395509299",
                                    "--channel", "1218071208197623880", discord=staff_message())
        self.assertEqual(code, 0, line)
        self.assertIn("transition=requester-unblock", line)
        wait = self.wait()
        self.assertEqual((wait.data["blocked"], wait.data["escalation"]), (None, None))
        self.assertGreater(wait.generation, generation)
        self.assertEqual(self.questions(f"id='{owner_question}'")[0]["status"], "done")

    def test_staff_messages_never_settle_an_authority_blocker_or_an_unverified_source(self):
        self.unacknowledged()
        self.helio("work", "block", "--issue", "7", "--reason", "Great Peak balance is undecided")
        code, line = self.helio("pr", "phase", "decide", "--issue", "7", "--message", "1", "--channel", "2",
                                discord=staff_message(refusal="message author is not trusted"))
        self.assertEqual(code, 1, line)
        self.assertIsNotNone(self.wait().data["blocked"])
        self.setUp()
        self.unacknowledged()
        self.helio("work", "block", "--issue", "7", "--kind", "authority", "--reason", "the fix must edit main.py")
        code, line = self.helio("pr", "phase", "decide", "--issue", "7", "--message", "1", "--channel", "2",
                                "--option", "Unblock and continue", discord=staff_message())
        self.assertEqual(code, 1, line)
        self.assertIsNotNone(self.wait().data["blocked"])

    def test_staff_messages_never_clear_an_environment_or_authority_blocker_through_work_unblock(self):
        """Gate review 2026-12-04: `work unblock --message` ignored the kind, bypassing the re-check and the owner."""
        for kind in ("environment", "authority"):
            with self.subTest(kind=kind):
                self.setUp()
                self.unacknowledged()
                self.helio("work", "block", "--issue", "7", "--kind", kind, "--reason", "x")
                code, line = self.helio("work", "unblock", "--issue", "7", "--message", "1", "--channel", "2",
                                        discord=staff_message())
                self.assertEqual(code, 1, line)
                self.assertIsNotNone(self.wait().data["blocked"])
        self.setUp()
        self.unacknowledged()
        self.helio("work", "block", "--issue", "7", "--kind", "authority", "--reason", "edits main.py", "--question", "q9")
        self.assertEqual(self.wait().data["blocked"]["need"], "authority")  # a linked question keeps it the owner's

    def test_a_staff_decision_must_postdate_the_blocker_and_name_the_issue(self):
        """Gate review 2026-12-04: an old accepted message about another issue cleared a new blocker."""
        self.unacknowledged()
        self.helio("work", "block", "--issue", "7", "--reason", "Great Peak balance is undecided")
        for reader, refusal in ((staff_message(sent="2020-01-01T00:00:00+00:00"), "predates this blocker"),
                                (staff_message(content="Great maps to Great.", replied="Unrelated chat"), "names issue #7")):
            code, line = self.helio("work", "unblock", "--issue", "7", "--message", "1", "--channel", "2", discord=reader)
            self.assertEqual(code, 1, line)
            self.assertIn(refusal, line)
        self.assertIsNotNone(self.wait().data["blocked"])
        code, line = self.helio("work", "unblock", "--issue", "7", "--message", "1", "--channel", "2", discord=staff_message())
        self.assertEqual(code, 0, line)
        self.assertIsNone(self.wait().data["blocked"])

    def test_an_owner_option_given_as_a_message_takes_the_owner_transition(self):
        """Gate review 2026-12-04: the owner's "Stop this work" sent as a message resumed the worker instead."""
        self.unacknowledged()
        self.helio("work", "block", "--issue", "7", "--reason", "Great Peak balance is undecided")
        self.custody.poll(0)
        self.custody.poll(91)
        code, line = self.helio("pr", "phase", "decide", "--issue", "7", "--message", "1", "--channel", "2",
                                "--option", "Stop this work", discord=owner_message)
        self.assertEqual(code, 0, line)
        self.assertNotIn("requester-unblock", line)
        self.assertTrue(json.loads(self.custody.lane_path.read_text())["receipt"]["abandoned"])

    def test_a_question_asked_after_blocking_is_linked_to_the_blocker(self):
        """Gate review 2026-12-04: the documented block, ask, block --question flow silently kept no question."""
        self.unacknowledged()
        self.helio("work", "block", "--issue", "7", "--reason", "Great Peak balance is undecided")
        code, line = self.helio("work", "block", "--issue", "7", "--reason", "asked staff", "--question", "q1")
        self.assertEqual(code, 0, line)
        self.assertEqual(self.wait().data["blocked"]["question"], "q1")

    def test_a_staff_question_transferred_to_custody_still_reaches_the_owner_after_a_day(self):
        """Gate review 2026-12-04: a transferred worker question filled the owner slot and stopped the clock."""
        self.unacknowledged()
        with contextlib.closing(self.questions_db()) as db:
            db.execute("INSERT INTO questions (id,fingerprint,lane,audience,recipient,question,status,updated) "
                       "VALUES ('q1','q1','issue7-regression','staff','1','Good and Great, or Great only?','awaiting_answer',1)")
            db.commit()
        self.helio("work", "block", "--issue", "7", "--reason", "Good and Great, or Great only?", "--question", "q1")
        for minute in (0, 31, 91, 600):
            self.custody.poll(minute)
        self.assertEqual(self.questions("audience='owner'"), [])
        self.custody.poll(24 * 60 + 1)
        self.assertEqual(len(self.questions("audience='owner'")), 1)
        self.assertEqual(self.wait().data["blocked"]["question"], "q1")  # staff can still settle it

    def test_staff_never_clear_an_environment_blocker_that_has_a_question_or_an_owner_park(self):
        """Gate re-review 2026-12-04: the kind lookup skipped blockers with a linked question; parks were not checked."""
        self.unacknowledged()
        code, line = self.helio("work", "block", "--issue", "7", "--kind", "environment", "--reason", "x", "--question", "q9")
        self.assertEqual(code, 1, line)  # an environment blocker is repaired, never linked to a question
        self.helio("work", "block", "--issue", "7", "--kind", "environment", "--reason", "x")
        code, line = self.helio("work", "unblock", "--issue", "7", "--message", "1", "--channel", "2", discord=staff_message())
        self.assertEqual(code, 1, line)
        self.setUp()
        self.unacknowledged()
        self.helio("work", "block", "--issue", "7", "--reason", "Great Peak balance is undecided")
        wait = self.wait()
        S["save"](self.custody.store, replace(wait, data={**wait.data, "blocked": {**wait.data["blocked"], "parked": True}}))
        code, line = self.helio("work", "unblock", "--issue", "7", "--message", "1", "--channel", "2", discord=staff_message())
        self.assertEqual(code, 1, line)
        self.assertIn("parked", line)

    def test_only_the_blockers_own_settled_question_clears_it(self):
        """Gate re-review 2026-12-04: another answered question of the lane, or an unsettled reply, cleared it."""
        self.unacknowledged()
        self.answered_question("q1", author=TRUSTED)
        self.answered_question("q2", author=TRUSTED)
        self.helio("work", "block", "--issue", "7", "--reason", "Good and Great, or Great only?", "--question", "q1")
        with patch.dict(os.environ, {"DORI_DISCORD_TRUSTED_IDS": TRUSTED}):
            code, line = self.helio("work", "unblock", "--issue", "7", "--question", "q2")
            self.assertEqual(code, 1, line)
            self.assertIn("waits on question q1", line)
            self.set_question("q1", disposition="unsettled", status="done")
            code, line = self.helio("work", "unblock", "--issue", "7", "--question", "q1")
            self.assertEqual(code, 1, line)
            self.assertIn("unsettled", line)
            self.set_question("q1", disposition=None)
            code, line = self.helio("work", "unblock", "--issue", "7", "--question", "q1")
        self.assertEqual(code, 0, line)
        self.assertIsNone(self.wait().data["blocked"])

    def test_an_owner_message_without_an_option_never_resumes_after_the_owner_was_asked(self):
        """Gate re-review 2026-12-04: "Stop this work" sent without --option took the resume path."""
        self.unacknowledged()
        self.helio("work", "block", "--issue", "7", "--reason", "Great Peak balance is undecided")
        self.custody.poll(0)
        self.custody.poll(91)
        code, line = self.helio("pr", "phase", "decide", "--issue", "7", "--message", "1", "--channel", "2",
                                discord=staff_message(author=OWNER))
        self.assertEqual(code, 1, line)
        self.assertIn("--option LABEL", line)
        self.assertIsNotNone(self.wait().data["blocked"])

    def test_a_busy_worker_blocked_on_staff_is_freed_by_the_controller_not_the_owner(self):
        """Gate review round 3: a busy worker's delivered staff question reached the owner at 90 minutes, and a later
        transfer could overwrite that owner question. The worker already finished its phase by blocking, so the
        controller stops it with its checkpoint and the decision stays with staff on the 24-hour clock."""
        self.custody.safe_release = False
        self.lane(pane="w1:p2", launchState="started", status="working")
        with contextlib.closing(self.questions_db()) as db:
            db.execute("INSERT INTO questions (id,fingerprint,lane,audience,recipient,question,status,updated) "
                       "VALUES ('q1','q1','issue7-regression','staff','1','Round?','awaiting_answer',1)")
            db.commit()
        self.helio("work", "block", "--issue", "7", "--reason", "awaiting answer", "--question", "q1")
        for minute in (0, 31, 91, 600):
            self.custody.poll(minute)
        wait = self.wait()
        self.assertEqual(self.questions("audience='owner'"), [])
        self.assertEqual((wait.data["blocked"]["transferred"], self.questions("id='q1'")[0]["lane"]),
                         ("custody-issue7", "custody-issue7"))
        self.assertTrue(any("Stopped the blocked worker" in item["detail"] for item in wait.data["notices"]))
        self.custody.poll(24 * 60 + 1)
        self.assertEqual(len(self.questions("audience='owner'")), 1)

    def test_environment_blockers_clear_only_through_the_leads_re_check(self):
        """Gate review round 4: an owner message skipped the re-check; a linked question could disable it."""
        self.unacknowledged()
        code, line = self.helio("work", "block", "--issue", "7", "--kind", "environment", "--reason", "x", "--question", "q9")
        self.assertEqual(code, 1, line)
        self.helio("work", "block", "--issue", "7", "--kind", "environment", "--reason", "stale interpreter")
        code, line = self.helio("work", "unblock", "--issue", "7", "--message", "1", "--channel", "2",
                                discord=staff_message(author=OWNER))
        self.assertEqual(code, 1, line)
        self.assertIn("--lead", line)
        self.assertIsNotNone(self.wait().data["blocked"])

    def test_an_owner_tap_being_recorded_wins_over_a_concurrent_staff_decision(self):
        """Gate review round 4: a staff settlement could retire the owner's question while Discord recorded Stop."""
        self.unacknowledged()
        self.helio("work", "block", "--issue", "7", "--reason", "Great Peak balance is undecided")
        self.custody.poll(0)
        self.custody.poll(91)
        owner_question = self.wait().data["escalation"]["question"]
        self.set_question(owner_question, status="answering")  # Discord has claimed the owner's click
        code, line = self.helio("work", "unblock", "--issue", "7", "--message", "1", "--channel", "2", discord=staff_message())
        self.assertEqual(code, 1, line)
        self.assertIn("meanwhile", line)
        self.assertEqual(self.questions(f"id='{owner_question}'")[0]["status"], "answering")
        self.assertIsNotNone(self.wait().data["blocked"])

    def test_a_discord_block_quote_never_binds_a_staff_message_to_the_issue(self):
        """Gate review round 4: only the `>>>` line was dropped; the quoted lines after it still named the issue."""
        self.unacknowledged()
        self.helio("work", "block", "--issue", "7", "--reason", "Great Peak balance is undecided")
        code, line = self.helio("work", "unblock", "--issue", "7", "--message", "1", "--channel", "2", discord=staff_message(
            content="Thanks\n>>> earlier note\nabout #7 here", replier="400000000000000004"))
        self.assertEqual(code, 1, line)

    def test_an_interrupted_controller_release_is_finished_later_and_never_read_as_an_owner_hold(self):
        """Gate review round 4: pause succeeded, reclaim was refused once, and the paused lane looked like an owner hold."""
        self.custody.safe_release = False
        self.lane(pane="w1:p2", launchState="started", status="working")
        with contextlib.closing(self.questions_db()) as db:
            db.execute("INSERT INTO questions (id,fingerprint,lane,audience,recipient,question,status,updated) "
                       "VALUES ('q1','q1','issue7-regression','staff','1','Round?','awaiting_answer',1)")
            db.commit()
        self.helio("work", "block", "--issue", "7", "--reason", "awaiting answer", "--question", "q1")
        refused = []

        def flaky(argv, stdin=None):
            if argv[:2] == ["dori", "reclaim"] and "--stop" in argv and not refused:
                refused.append(argv)
                raise RuntimeError("REFUSED transient")
            return self.custody.run(argv, stdin)
        for minute in (0, 31):
            self.custody.poll(minute)
        self.custody.poll(91, run=flaky)
        self.assertTrue(refused)
        self.assertTrue(self.wait().data["blocked"].get("releasing"))
        self.custody.poll(92)
        wait = self.wait()
        self.assertNotIn("releasing", wait.data["blocked"])
        self.assertEqual(wait.data["blocked"]["transferred"], "custody-issue7")
        self.assertFalse(any(item["status"] == "held" for item in wait.data["notices"][-3:]))
        self.assertEqual(self.questions("audience='owner'"), [])

    def test_a_refused_staff_decision_leaves_the_owners_question_answerable(self):
        """Gate review round 5: the owner's question was claimed before the authority refusal and its buttons died."""
        self.unacknowledged()
        self.helio("work", "block", "--issue", "7", "--kind", "authority", "--reason", "edits main.py")
        self.custody.poll(0)
        owner_question = self.wait().data["escalation"]["question"]
        before = self.questions(f"id='{owner_question}'")[0]["status"]
        code, line = self.helio("work", "unblock", "--issue", "7", "--message", "1", "--channel", "2", discord=staff_message())
        self.assertEqual(code, 1, line)
        self.assertEqual(self.questions(f"id='{owner_question}'")[0]["status"], before)

    def test_only_this_lanes_own_staff_question_can_be_linked(self):
        """Gate review round 5: linking issue 8's owner question to issue 7 let the controller move it."""
        self.unacknowledged()
        with contextlib.closing(self.questions_db()) as db:
            db.execute("INSERT INTO questions (id,fingerprint,lane,audience,recipient,question,status,updated) VALUES "
                       "('q8','q8','issue8-other','staff','1','Other?','awaiting_answer',1),"
                       "('qo','qo','custody-issue7','owner','1','Owner?','awaiting_answer',1)")
            db.commit()
        for question in ("q8", "qo"):
            code, line = self.helio("work", "block", "--issue", "7", "--reason", "x", "--question", question)
            self.assertEqual(code, 1, line)
        self.assertIsNone(self.wait().data.get("blocked"))

    def test_code_spans_of_any_length_never_bind_a_staff_message(self):
        self.unacknowledged()
        self.helio("work", "block", "--issue", "7", "--reason", "Great Peak balance is undecided")
        code, line = self.helio("work", "unblock", "--issue", "7", "--message", "1", "--channel", "2", discord=staff_message(
            content="Thanks ``see ` #7 here``", replier="400000000000000004"))
        self.assertEqual(code, 1, line)

    def test_a_blocker_before_any_submit_is_pre_submit_even_without_a_work_request(self):
        """Issue 67: autofix lanes hold no work request, so every blocker was labelled post-submit."""
        code, line = self.helio("work", "block", "--issue", "7", "--kind", "environment", "--reason", "stale interpreter")
        self.assertEqual(code, 0, line)
        self.assertIn("stage=pre-submit", line)

    # S13, S15, S16

    def test_an_unknown_pr_state_reaches_the_owner_at_90_minutes(self):
        self.handed_off()
        self.custody.pr_state = "UNKNOWN"
        for minute in (1, 32, 92):
            self.custody.poll(minute)
        self.assertEqual(self.wait().data["escalation"]["kind"], "stalled")

    def test_ready_but_a_busy_lane_is_reported_after_30_minutes(self):
        self.handed_off()
        self.custody.mode, self.custody.safe_release = "pass", False
        self.custody.poll(1)
        self.custody.poll(32)
        self.assertTrue(any("ready, but the worker lane has not closed" in item["detail"] for item in self.wait().data["notices"]))

    def test_requirements_changed_after_merge_complete_the_lane_and_ask_for_a_follow_up(self):
        self.handed_off()
        self.edit_issue(REQUIREMENTS, "Clarified after merge.", "--unsourced")
        self.custody.pr_state = "MERGED"
        self.custody.publication.github.issue["state"] = "CLOSED"
        self.custody.poll(1)
        details = [item["detail"] for item in self.wait().data["notices"]]
        self.assertTrue(any("Canonical PR merged" in detail for detail in details))
        self.assertEqual(self.wait().data["escalation"]["kind"], "follow-up")
        self.assertEqual([row["lane"] for row in self.questions()], ["custody-issue7"])

    # E3: expiry, parking (never a re-ask) and a late answer

    def test_an_unanswered_question_parks_without_asking_again_and_a_later_message_resumes(self):
        self.handed_off()
        self.custody.pr_state = "CLOSED"
        self.custody.poll(1)
        first = self.wait().data["escalation"]["question"]
        self.set_question(first, status="expired")
        self.custody.poll(2)
        self.assertTrue(self.wait().data["blocked"]["parked"])
        self.custody.poll(200)
        self.assertEqual(len(self.questions()), 1)
        code, line = self.helio("pr", "phase", "decide", "--issue", "7", "--message", "1400000000000000000", "--channel",
                                "1500000000000000000", "--option", "Reopen the PR and continue", discord=owner_message)
        self.assertEqual(code, 0, line)
        self.assertEqual(self.custody.reopened, [lifecycle.fixture.publication.URL])

    def test_an_answer_given_before_the_question_was_linked_is_applied_without_asking_again(self):
        self.handed_off()
        self.custody.pr_state = "CLOSED"
        detail = f"PR {lifecycle.fixture.publication.URL} was closed without merge. Nothing is reopened without your answer."
        options = list(E["OPTIONS"]["pr-closed"])
        wait = self.wait()
        qid, _ = E["ask"](self.custody.store, 7, E["wording"](wait, detail, options), options)
        self.set_question(qid, status="answered", answer_author=OWNER, answer_text=options[0], answer_source="component")
        S["save"](self.custody.store, replace(wait, data={**wait.data, "escalation": {
            "kind": "pr-closed", "at": 1.0, "question": None, "options": options, "detail": detail}, "blocked": {
            "reason": detail, "at": 1.0, "stage": "controller", "kind": "pr-closed", "question": None}}))
        self.custody.poll(1)
        self.assertEqual(self.wait().data["escalation"]["question"], qid)
        self.assertEqual(len(self.questions()), 1)
        self.assertTrue(any(item["detail"].startswith(f"Owner answered {qid}") for item in self.wait().data["notices"]))

    def test_a_long_escalation_detail_reaches_the_owner_as_whole_sentences(self):
        # Given: a decision whose explanation runs past the question's 900-character detail limit
        self.handed_off()
        detail = "The beta database refused the worker's write while it was saving the result. " * 10 + \
                 "It needs a decision about whether the remaining records should be retried or left alone. " * 3

        # When: the controller escalates it to the owner
        E["escalate"](self.custody.store, self.wait(), "pr-closed", detail, 1.0)

        # Then: the owner reads complete sentences, never a sentence cut off mid-word
        shown = self.questions()[-1]["question"].split("\n")[1].removesuffix("…").rstrip()
        self.assertTrue(detail.startswith(shown) and shown.endswith("."), shown[-60:])

    def test_an_owner_question_cannot_be_closed_by_a_bare_ack(self):
        self.handed_off()
        self.custody.pr_state = "CLOSED"
        self.custody.poll(1)
        qid = self.tap("Stop this work")
        questions = lifecycle.runpy.run_path(str(lifecycle.ROOT / "scripts/helio-questions.py"))
        with patch("sys.argv", ["helio-questions.py", "ack", qid]), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "helio pr phase decide --issue 7"):
                questions["main"]()
        self.assertEqual(self.questions()[0]["status"], "answered")


    # Gate review fixes

    def stalled_unknown(self) -> None:
        self.handed_off()
        self.custody.pr_state = "UNKNOWN"
        for minute in (1, 32, 92):
            self.custody.poll(minute)

    def test_a_button_answer_cannot_be_overridden_by_option(self):
        self.handed_off()
        self.custody.pr_state = "CLOSED"
        self.custody.poll(1)
        qid = self.tap("Stop this work")
        code, line = self.decide(qid, "--option", "Reopen the PR and continue")
        self.assertEqual((code, self.custody.reopened, self.questions()[0]["status"]), (1, [], "answered"))
        self.assertIn("button answer is applied as given", line)

    def test_a_creation_grant_needs_the_current_owner(self):
        grant = self.plan["WORK"]["create_grant"]("o/r", 7, "q9", "Create the follow-up issue", ("create",), OWNER, "0" * 64,
                                                  datetime.datetime.now(datetime.timezone.utc))
        body = self.custody.store.state.parent / "new.md"
        body.write_text("- Something new.")
        with patch.dict(os.environ, {"DORI_DISCORD_OWNER_ID": TRUSTED}):
            code, line = self.issue_command("followup", "--previous", "7", "--grant", grant, "--related", "--title", "New",
                                            "--body-file", str(body), "--labels", "bug")
        self.assertNotEqual(code, 0, line)
        self.assertEqual(self.custody.publication.github.created, {})

    def test_a_parked_decision_keeps_its_stop_history_is_listed_for_the_owner_and_a_later_message_resumes_it(self):
        self.stalled_unknown()
        qid = self.tap("I'll take it over")
        self.assertEqual(self.decide(qid)[0], 0)
        wait = self.wait()
        self.assertTrue(wait.data["blocked"]["parked"])
        self.assertGreaterEqual(wait.data["stops"][-1]["until"] - wait.data["stops"][-1]["since"], 90 * 60)
        upkeep = lifecycle.runpy.run_path(str(lifecycle.ROOT / "scripts/helio_decision_upkeep.py"))
        [item] = upkeep["waiting_on_owner"](self.custody.store.state)
        self.assertEqual((item["issue"], item["decision"], item["parked"]), (7, "stalled", True))
        self.custody.poll(300)
        self.assertEqual(len(self.questions()), 1)
        code, line = self.helio("pr", "phase", "decide", "--issue", "7", "--message", "1400000000000000000", "--channel",
                                "1500000000000000000", "--option", "Try again", discord=owner_message)
        self.assertEqual(code, 0, line)
        self.assertEqual((self.wait().generation, self.wait().data["intent"]["kind"]), (2, "wake"))

    def test_a_requester_hold_is_a_legitimate_wait_never_an_owner_question(self):
        self.handed_off()
        held = lambda *a, **k: (_ for _ in ()).throw(AUTH["Refused"]("Held by the requester (no-pr)"))
        with patch.dict(C["P"], {"access": held}):
            for minute in (1, 32, 92):
                self.custody.poll(minute)
        self.assertEqual((self.wait().data["status"], self.wait().data.get("escalation"), self.questions()), ("held", None, []))

    def test_an_unfinished_phase_without_an_active_worker_reaches_the_lead(self):
        self.custody.start_goal()
        self.lane(status="hibernated", pane=None)
        self.custody.poll(0)
        self.custody.poll(31)
        self.assertTrue(any("no active worker" in item["detail"] for item in self.wait().data["notices"]))

    def test_an_unreadable_custody_record_reaches_the_lead_then_the_owner(self):
        with self.custody.store.operations() as db:
            db.execute("UPDATE pr_waits SET data='null' WHERE issue=7")
        lines = []
        for minute in (0, 31, 91):
            lines += C["watch"](self.custody.store, self.custody.run, set(), self.custody.now + minute * 60)
        self.assertTrue(any("unreadable for 31 min" in line for line in lines))
        self.assertTrue(any("asked owner" in line for line in lines))
        self.assertEqual([row["lane"] for row in self.questions()], ["custody-issue7"])


    # Re-review fixes

    def test_try_once_more_with_a_busy_worker_waits_for_a_safe_release(self):
        self.handed_off()
        self.custody.mode = "assertion"
        self.custody.poll(1)
        self.worker_round(2)
        self.custody.poll(2)
        self.worker_round(3)
        self.custody.poll(3)
        self.custody.safe_release = False
        self.lane(status="working", pane="w1:p2", launchState="started")  # the worker is still busy in its session
        qid = self.tap("Try once more")
        code, line = self.decide(qid)
        self.assertEqual(code, 0, line)
        self.custody.poll(4)
        self.assertEqual((self.wait().generation, self.wait().data["blocked"], self.wait().data.get("escalation")), (3, None, None))
        self.custody.poll(35)  # the approved round waits on a busy worker: a bounded stop, not a silent retry
        self.assertTrue(any("approved repair is waiting" in item["detail"] for item in self.wait().data["notices"]))
        self.custody.poll(95)
        self.assertEqual(self.wait().data["escalation"]["options"][0], E["BUSY"])
        qid = self.tap(E["BUSY"])
        code, line = self.decide(qid)
        self.assertEqual(code, 0, line)
        wait = self.wait()
        self.assertEqual((wait.generation, wait.data["intent"]["observation"]), (4, wait.data["pending"]))
        self.custody.safe_release = True
        self.custody.poll(96)  # the controller delivers the resumed wake
        self.worker_round(4)  # the resumed round also changes nothing: ask again, no fifth round
        self.custody.poll(97)
        self.assertEqual((self.wait().generation, self.wait().data["escalation"]["kind"]), (4, "repair-exhausted"))

    def test_a_follow_up_answer_settles_the_merged_change_and_is_not_asked_again(self):
        for option in ("No follow-up", "Create the follow-up issue"):
            with self.subTest(option=option):
                self.setUp()
                self.handed_off()
                self.edit_issue(REQUIREMENTS, "Clarified after merge.", "--unsourced")
                self.custody.pr_state = "MERGED"
                self.custody.publication.github.issue["state"] = "CLOSED"
                self.custody.poll(1)
                qid = self.tap(option)
                body = self.custody.store.state.parent / "followup.md"
                body.write_text("- Round to whole seconds.")
                code, line = self.decide(qid, "--title", "Round waits", "--body-file", str(body))
                self.assertEqual(code, 0, line)
                self.lane(closedAt="2026-11-12T00:00:00Z", status="closed")  # Dori closes the completed lane
                for minute in (3, 34, 94):
                    self.custody.poll(minute)
                self.assertEqual((len(self.questions()), self.wait().data["blocked"], self.wait().data["terminal"]), (1, None, True))

    def test_a_requester_identity_failure_is_not_a_hold_and_reaches_the_owner(self):
        self.handed_off()
        refused = lambda *a, **k: (_ for _ in ()).throw(AUTH["Refused"]("Work requester identity differs from the saved publication."))
        with patch.dict(C["P"], {"access": refused}):
            for minute in (1, 32, 92):
                self.custody.poll(minute)
        self.assertEqual(self.wait().data["escalation"]["kind"], "authority")

    def test_a_record_with_a_malformed_blocker_reaches_the_damage_ladder(self):
        with self.custody.store.operations() as db:
            db.execute("UPDATE pr_waits SET data=json_set(data,'$.blocked',json('[\"invalid blocker\"]')) WHERE issue=7")
        lines = C["watch"](self.custody.store, self.custody.run, set(), self.custody.now)
        self.assertTrue(any(line.startswith("FOLLOWUP_WARN issue=7") for line in lines))

    def test_a_busy_worker_with_an_undelivered_question_gets_the_owners_stop_decision(self):
        self.custody.safe_release = False
        self.lane(pane="w1:p2", launchState="started", status="working")
        self.helio("work", "block", "--issue", "7", "--reason", "awaiting answer", "--question", "q1")
        with contextlib.closing(self.questions_db()) as db:
            db.execute("INSERT INTO questions (id,fingerprint,lane,audience,recipient,question,status,updated) "
                       "VALUES ('q1','q1','issue7-regression','staff','1','Round?','send_failed',1)")
            db.commit()
        for minute in (0, 31, 91):
            self.custody.poll(minute)
        escalation = self.wait().data["escalation"]
        self.assertEqual((escalation["kind"], escalation["options"][0]), ("worker-blocked", E["BUSY"]))
        qid = self.tap(E["BUSY"])
        code, line = self.decide(qid)
        self.assertEqual(code, 0, line)
        wait = self.wait()
        self.assertEqual((json.loads(self.custody.lane_path.read_text())["status"], self.questions("id='q1'")[0]["lane"],
                          wait.data["escalation"]["question"], wait.data["blocked"]["transferred"]),
                         ("hibernated", "custody-issue7", "q1", "custody-issue7"))


    def test_an_unanswered_follow_up_keeps_its_lifecycle_after_the_merged_lane_closes(self):
        self.handed_off()
        self.edit_issue(REQUIREMENTS, "Clarified after merge.", "--unsourced")
        self.custody.pr_state = "MERGED"
        self.custody.publication.github.issue["state"] = "CLOSED"
        self.custody.poll(1)
        first = self.wait().data["escalation"]["question"]
        self.lane(closedAt="2026-11-12T00:00:00Z", status="closed")
        self.custody.poll(2)
        self.assertFalse(self.wait().data["terminal"])
        upkeep = lifecycle.runpy.run_path(str(lifecycle.ROOT / "scripts/helio_decision_upkeep.py"))
        self.assertEqual([item["decision"] for item in upkeep["waiting_on_owner"](self.custody.store.state)], ["follow-up"])
        self.set_question(first, status="expired")
        self.custody.poll(3)
        self.assertTrue(self.wait().data["blocked"]["parked"])  # never asked again; a later owner message decides
        self.assertEqual(len(self.questions()), 1)
        code, line = self.helio("pr", "phase", "decide", "--issue", "7", "--message", "1400000000000000000", "--channel",
                                "1500000000000000000", "--option", "No follow-up", discord=owner_message)
        self.assertEqual(code, 0, line)
        self.custody.poll(4)
        self.assertTrue(self.wait().data["terminal"])


    def test_a_rework_waiting_on_a_busy_worker_never_completes_on_the_old_verification(self):
        self.handed_off()
        self.answered_question("q1")
        self.edit_issue(REQUIREMENTS, "Owner answered: whole seconds.", "--question", "q1")
        self.set_question("q1", status="done")
        self.custody.safe_release = False
        self.lane(status="working", pane="w1:p2", launchState="started")
        self.custody.mode = "pass"
        for minute in (1, 2, 3):
            self.custody.poll(minute)
        wait = self.wait()
        self.assertEqual((wait.generation, bool(wait.data["rescope"])), (1, True))
        self.assertNotIn(wait.data["status"], ("ready", "settled"))
        self.assertFalse(json.loads(self.custody.lane_path.read_text()).get("acknowledged"))
        self.custody.safe_release = True
        self.custody.poll(4)
        self.assertEqual((self.wait().generation, self.wait().data["intent"]["kind"]), (2, "wake"))


    def test_a_merge_before_a_pending_rework_starts_keeps_the_new_requirements_as_a_follow_up_decision(self):
        self.handed_off()
        self.answered_question("q1")
        self.edit_issue(REQUIREMENTS, "Owner answered: whole seconds.", "--question", "q1")
        self.set_question("q1", status="done")
        self.custody.safe_release = False
        self.lane(status="working", pane="w1:p2", launchState="started")
        self.custody.poll(1)
        self.assertTrue(self.wait().data["rescope"])
        self.custody.pr_state = "MERGED"
        self.custody.publication.github.issue["state"] = "CLOSED"
        self.custody.poll(2)
        wait = self.wait()
        self.assertEqual((wait.data["escalation"]["kind"], wait.data["terminal"]), ("follow-up", False))


if __name__ == "__main__":
    unittest.main()
