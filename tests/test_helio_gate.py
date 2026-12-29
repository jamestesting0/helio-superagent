"""Offline publication, feedback and native receipt boundaries."""

import hermetic  # noqa: F401
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from pr_custody_fixture import CLI, Custody, LANES, P, S, V

G = V["GATE"]
POST = G["POSTS"]
BODY = POST["issue_draft"](
    json.dumps(
        {
            "summary": "First card and filters are slow",
            "requirements": {"Opening": ["Show the first card quickly", "Update the changed filter quickly"]},
            "preserve": ["Keep score freshness"],
            "context": {"Reproduction": "Open fourteen populated bases"},
        }
    )
).strip()
SCOPE = V["digest"](BODY)


def evidence():
    return dict(
        scope=[
            dict(id=k, status="met", evidence="tests/test_regression.py", check="replay", actual="passed")
            for k in G["criteria"](BODY, SCOPE)["scope"]
        ],
        done_when=[],
        related="Open, next, back and filter",
        control="Expired scores refresh",
        self_review="tested stale data",
    )


def task(number=7, risk="consequential"):
    return LANES["Task"]("o/r", number, "Fix performance", "autofix", "standing", "github:o/r#7", gate_risk=risk)


class GateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)

    def enroll(self, number=7, mode="enforced", risk="consequential"):
        return G["admit"](self.state, task(number, risk), BODY, SCOPE, mode, "advisory")

    def test_requirements_preserve_and_performance_cannot_be_substituted(self):
        ids = G["criteria"](BODY, SCOPE)
        rows = evidence()["scope"]
        self.assertEqual(len(rows), 3)
        self.assertNotIn("fourteen", str(ids))
        self.assertIn("fourteen", G["outcome"](BODY)["context_only"])
        for wrong in ([], rows[:1], rows[:2], [rows[0], rows[0], rows[2]], rows[::-1], rows + rows[:1]):
            with self.assertRaises(ValueError):
                G["validate"](ids, dict(evidence(), scope=wrong), "unknown", None)
        with self.assertRaises(ValueError):
            G["validate"](G["criteria"](BODY, "new"), evidence(), "unknown", None)
        with self.assertRaisesRegex(ValueError, "baseline"):
            G["validate"](ids, evidence(), "performance", None)
        G["validate"](ids, evidence(), "consequential", None)

    def test_copy_skip_checks_the_real_diff_and_never_ignores_access_control(self):
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.state, text=True).strip()

        git("init", "-q")
        path = self.state / "view.py"

        def commit(role, year):
            path.write_text(f'if role == "{role}":\n    discord.Embed(title="Season {year}")\n')
            git("add", "view.py")
            git("-c", "user.name=Fixture", "-c", "user.email=test@example.test", "commit", "-qm", "fixture")
            return git("rev-parse", "HEAD")

        base = commit("staff", 2025)
        self.enroll(risk="static")
        job = G["load"](self.state, "o/r", 7)
        facts = dict(
            result=dict(risk="local", local_paths=["view.py"], outputs=["winners", "leaderboard"]), feedback=[]
        )

        def skip(head):
            return G["can_skip"](job, dict(scope=SCOPE, base=base, head=head), facts, self.state)

        self.assertTrue(skip(commit("staff", 2026)))
        self.assertFalse(skip(commit("member", 2026)))

        tests = self.state / "tests"
        tests.mkdir()
        screens = tests / "visual.py"
        screens.write_text('def current(): return 1\nSCREENS = {"current":current}\n')
        check = tests / "labels.py"
        check.write_text("def test_label(self):\n    self.assertTrue(active)\n")
        git("add", "tests")
        base = commit("staff", 2025)
        screens.write_text(
            'def current(): return 1\ndef extra(): return 2\nSCREENS = {"current":current, "extra":extra}\n'
        )
        check.write_text(check.read_text() + '    self.assertIn("2026", title)\n')
        facts["result"]["local_paths"].extend(["tests/visual.py", "tests/labels.py"])
        git("add", "tests")
        self.assertTrue(skip(commit("staff", 2026)))
        check.write_text("def test_label(self):\n    self.assertTrue(True)\n")
        git("add", "tests")
        self.assertFalse(skip(commit("staff", 2026)))

    def test_large_snapshot_diff_only_and_private_json_stays_out(self):
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.state, text=True).strip()

        git("init", "-q")
        directory = self.state / "tests/snapshots"
        directory.mkdir(parents=True)
        path = directory / "surface.json"
        lines = ["["] + [json.dumps(f"{i:08d}") + "," for i in range(50000)] + [json.dumps("end"), "]"]

        def commit():
            path.write_text("\n".join(lines))
            git("add", ".")
            git("-c", "user.name=Fixture", "-c", "user.email=test@example.test", "commit", "-qm", "snapshot")
            return G["READER"]["Snapshot"](self.state, git("rev-parse", "HEAD"))

        base = commit()
        lines[203] = '  "alternate",'
        updated = commit()
        self.assertNotIn("tests/snapshots/surface.json", updated.files)
        self.assertIn("alternate", updated.patch(base.revision)[0])
        (directory / "credentials.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "restricted"):
            commit().patch(updated.revision)

    def test_plan_revision_and_preserve_rows_are_part_of_the_contract(self):
        plan = dict(
            scope=dict(changes=[dict(where="Live", today="Immediate", after="Saved")]),
            done_when=["Check war"],
            revision=1,
        )
        ids = G["criteria"](BODY, SCOPE, plan)
        self.assertEqual(len(ids["requirements"]), 3)
        self.assertIn("Check war", ids["done_when"].values())
        self.assertNotEqual(ids, G["criteria"](BODY, SCOPE, dict(plan, revision=2)))

    def test_new_autofix_cli_requires_coverage_and_publishes_in_shadow_without_a_model(self):
        import test_helio_autofix as auto

        world = auto.AutofixTests()
        self.addCleanup(world.doCleanups)
        world.setUp()
        self.state = Path(world.env["DORI_STATE_DIR"])
        self.enroll(mode="shadow")
        world.data["issue"]["body"] = BODY
        world.data["issue"]["labels"].append({"name": "confirmed"})
        rejected = world.invoke("submit")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertFalse((world.root / "published").exists())
        result = world.root / "result.json"
        result.write_text(json.dumps(evidence()))
        proc = subprocess.run(
            [
                sys.executable,
                str(auto.SCRIPT),
                "submit",
                "--issue",
                "7",
                "--result-file",
                str(result),
                "--summary-file",
                str(world.summary),
            ],
            env=world.env,
            text=True,
            capture_output=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue((world.root / "body").read_text().startswith("Fixes #7"))
        self.assertIn("Keep score freshness", (world.root / "body").read_text())
        self.assertNotIn("APPROVE", proc.stdout)
        job = G["load"](self.state, "o/r", 7)
        self.assertIn("preflight", job["error"])
        self.assertEqual(job["runs"], [])

    def test_shadow_ten_and_unknown_architect_fallback(self):
        with patch.dict(G["admit"].__globals__, spawn=lambda *args: None):
            for i in range(10):
                self.assertTrue(self.enroll(i + 1, "shadow", "unknown"))
            self.assertFalse(self.enroll(11, "shadow"))
        G["decide"](self.state, "o/r", 7, {}, "timeout")
        self.assertEqual(G["load"](self.state, "o/r", 7)["route"], "required")
        self.enroll()
        self.assertEqual(G["load"](self.state, "o/r", 7)["mode"], "shadow")

    def test_racing_claims_interruption_no_fourth_slot_or_second_pr(self):
        self.enroll()

        def reserve(key):
            with G["ledger"](self.state) as db:
                job = G["get"](db, "o/r", 7)
                return G["reserve"](db, job, key, len(job["runs"]) + 1, {}, {}, time.time())

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(reserve, ["one", "one"])), ["pending", "queued"])
        for key in ("two", "three", "four"):
            with G["ledger"](self.state) as db:
                G["bind_pr"](db, "o/r", 7, "url")
                job = G["get"](db, "o/r", 7)
                job["runs"][-1].update(status="running", deadline=0)
                G["save"](db, job)
            if key == "four":
                with self.assertRaisesRegex(ValueError, "exhausted"):
                    reserve(key)
            else:
                self.assertEqual(reserve(key), "queued")
        with G["ledger"](self.state) as db, self.assertRaises(ValueError):
            G["bind_pr"](db, "o/r", 7, "second")
        self.assertEqual(len(G["load"](self.state, "o/r", 7)["runs"]), 3)

    def test_native_transcript_must_be_controller_task_with_matching_nonce(self):
        n = G["NATIVE"]
        route = dict(model=n["MODEL"], reasoning="medium")
        details = dict(
            status="completed",
            model=n["MODEL"],
            subagent_type=n["ROLE"],
            task_id="native",
            run_in_background=False,
            run_stats={"tool_calls": 0},
            resolved_model=dict(display=n["MODEL"], reasoning_effort="medium"),
        )
        text = json.dumps(dict(verdict="APPROVE", checked="Verified both routes", nonce="unique", findings=[]))

        def stream():
            return json.dumps(
                dict(
                    type="message_end",
                    message=dict(
                        role="toolResult",
                        toolName="task",
                        details=details,
                        content=[dict(type="text", text="Started" + text)],
                    ),
                )
            )

        self.assertEqual(n["receipt"](stream(), "unique", route)["task"], "native")
        with self.assertRaises(ValueError):
            n["receipt"](stream(), "replayed", route)
        details["run_stats"]["tool_calls"] = 1
        with self.assertRaises(ValueError):
            n["receipt"](stream(), "unique", route)

    def test_real_git_rejection_recheck_resume_and_bound_publication(self):
        w = Custody(self, handed_off=False)
        w.publication.github.issue["body"] = BODY
        self.state = w.store.state
        self.enroll()
        suite = V["autofix_result"](w.project, w.head, ["tests/test_regression.py"])
        facts = evidence()
        proof = w.publication.proof

        def submit():
            context = dict(
                issue=7,
                branch="helio/autofix-7",
                route="autofix",
                head=w.head,
                base=w.base,
                scope=SCOPE,
                authority=V["digest"](json.dumps(proof, sort_keys=True)),
                authority_proof=proof,
                job="issue-7",
                generation=S["load"](w.store, 7).generation,
            )
            return V["checkpoint"](
                w.store,
                w.project,
                context,
                suite,
                BODY,
                facts,
                "claim",
                None,
                None,
                argparse.Namespace(),
                w.publication.body(),
            )

        outcomes = iter(("REJECT", "APPROVE"))

        def reviewer(packet, *args):
            self.assertIn("value.py", packet["patch"])
            return dict(verdict=next(outcomes), checked="Consumer proved")

        with (
            patch.dict(G["NATIVE"], routing=lambda project: {}, invoke=reviewer),
            patch.dict(G["prepare"].__globals__, spawn=lambda *args: None),
        ):
            for i in range(2):
                self.assertIn("GATE_PENDING", submit()[1])
                self.assertIn("GATE_PENDING", submit()[1])
                G["run"](self.state, "o/r", 7)
                w.poll(i)
                self.assertEqual(S["load"](w.store, 7).generation, i + 2)
                w.start_goal()
                if not i:
                    with self.assertRaisesRegex(ValueError, "unchanged"):
                        submit()
                    facts["related"] += ". Verified the second consumer too."
            self.assertEqual(
                V["continuation"](w.store, 7, w.project, "helio/autofix-7", w.base, w.head, SCOPE, [], facts, "claim")[
                    "counts"
                ],
                suite["counts"],
            )
            identity, pending = submit()
            self.assertFalse(pending)
        publication = runpy.run_path(str(Path(__file__).parents[1] / "scripts/helio_pr_publication.py"))
        with w.store.operations() as db, self.assertRaisesRegex(V["Refused"], "claims"):
            V["bound"](
                db,
                "o/r",
                dict(
                    issue=7,
                    branch="helio/autofix-7",
                    head=w.head,
                    scope=SCOPE,
                    authority=proof,
                    verification=identity,
                    generated="Fixes #7\nSubstituted claims",
                ),
            )
        publication["publish"](
            w.store, 7, "helio/autofix-7", w.head, w.publication.body(), "Fix", proof, SCOPE, verification=identity
        )
        wait = P["handoff"](w.store, S["load"](w.store, 7), identity, w.run)
        self.assertEqual(wait.data["review"], "approved")
        w.mode = "pass"
        w.poll(4)
        self.assertIn(S["load"](w.store, 7).data["status"], ("ready", "settled"))
        self.assertEqual(len(G["load"](self.state, "o/r", 7)["runs"]), 2)

    def test_feedback_reopens_same_pr_without_changing_scope_or_replaying(self):
        w = Custody(self)
        w.mode = "pass"
        w.poll()
        lane = json.loads(w.lane_path.read_text())
        lane.update(status="closed", closedAt="2026-11-11T00:00:00Z")
        w.lane_path.write_text(json.dumps(lane))
        w.poll(1)
        old = S["load"](w.store, 7)
        target = {"message": "500", "channel": "300", "author": "100"}
        old.data["notices"][-1]["targets"] = [target]
        old = S["save"](w.store, old)
        old.data["notices"] = []  # the acknowledged result aged out of the notice window
        note = self.state / "note"
        note.write_text("War invite arrives early")
        source = dict(
            live={"content": "No", "message_reference": {"message_id": "901"}},
            payload={},
            owner="100",
            trusted=[],
            channel_ok=True,
            verify_source=lambda *args: "100",
        )
        with sqlite3.connect(w.store.state / "reply-sends.sqlite") as db:
            db.execute("CREATE TABLE reply_sends(target TEXT,text_hash TEXT,state TEXT,reply_id TEXT)")
            db.execute("INSERT INTO reply_sends VALUES ('500','event:300:completion-pr-o-r-8','sent','901')")
        args = argparse.Namespace(message="902", channel="300", note_file=note, shown_head=w.head)
        with patch.dict(CLI["feedback"].__globals__, feedback_source=lambda *args: source):
            with (
                patch.dict(source, live={"content": old.data["pr"] + "0"}),
                self.assertRaisesRegex(ValueError, "conversation"),
            ):
                CLI["feedback"](args, w.store, old, w.run)
            with patch.dict(old.data, head="b" * 40):
                args.shown_head = old.data["head"]
                with self.assertRaisesRegex(ValueError, "revision"):
                    CLI["feedback"](args, w.store, old, w.run)
            args.shown_head = w.head
            CLI["feedback"](args, w.store, old, w.run)
            self.assertIn("replay", CLI["feedback"](args, w.store, S["load"](w.store, 7), w.run))
            args.message = "903"
            CLI["feedback"](args, w.store, S["load"](w.store, 7), w.run)
        self.assertEqual(CLI["C"]["READINESS"]["inspect"]("o/r", w.pull(), w.run)[0], "FOLLOWUP_PR_WAIT")
        with self.assertRaisesRegex(ValueError, "feedback"):
            V["read"](w.store, w.verification)
        w.poll(2)
        w.poll(3)
        current = S["load"](w.store, 7)
        self.assertEqual(current.generation, old.generation + 1)
        self.assertEqual(current.data["scope"], old.data["scope"])
        self.assertEqual(current.data["pr"], old.data["pr"])
        self.assertEqual(len(current.data["feedback"]), 2)
        self.assertEqual(current.data["targets"][0]["message"], "903")
