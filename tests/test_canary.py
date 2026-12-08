import hermetic  # noqa: F401  # must precede anything that reads HOME or PATH
import json
import os
import runpy
import subprocess
from unittest.mock import patch
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
M = runpy.run_path(str(ROOT / "scripts/helio_canary.py"))
BETA_ONLY = lambda python, uri: (True, "Effective data privileges appear limited to elo_beta.")
ELO_BETA = "1245032861245898783"
DENY = ["elo_bot/db/**", "elo_bot/features/tokens/**", "main.py", "**/migrations/**", "*.env*"]


class Repository(unittest.TestCase):
    """A home with an Elo Bot checkout whose origin is a local repository, and beta environment files."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.origin, self.project = self.home / "origin", self.home / "PythonProjects/elo-bot"
        self.state = self.home / ".dori/elobot/state"
        self.state.mkdir(parents=True)
        setting = patch.dict(os.environ, {"HELIO_BETA_BOT_ID": ELO_BETA})
        setting.start()
        self.addCleanup(setting.stop)
        self.git(self.home, "init", "-q", "-b", "main", str(self.origin))
        for name in ("beta.py", "main.py", "elo_bot/db/models.py", "elo_bot/features/tokens/bets.py"):
            path = self.origin / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")
        self.commit("start")
        self.git(self.home, "clone", "-q", str(self.origin), str(self.project))
        python = self.project / ".venv/bin/python"
        python.parent.mkdir(parents=True)
        python.write_text("#!/bin/sh\n")
        python.chmod(0o700)
        config = self.home / ".dori/elobot"
        (config / "beta.env").write_text("BOT_BETA_TOKEN=t\nMONGO_DB_URL=mongodb://beta\n")
        (config / "beta-mongo.env").write_text("MONGO_DB_URL=mongodb://beta\n")
        for name in ("beta.env", "beta-mongo.env"):
            (config / name).chmod(0o600)

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message):
        self.git(self.origin, "add", "-A")
        self.git(self.origin, "commit", "-qm", message)

    def checks(self, probe=BETA_ONLY):
        return M["run_checks"](self.home, self.project, DENY, probe, lambda token: ELO_BETA)[1]


class CheckTests(Repository):
    def test_a_main_that_fits_the_kit_passes(self):
        self.assertEqual(self.checks(), {"beta-launch": None, "autofix-paths": None})

    def test_a_missing_entry_on_main_does_not_block_the_launcher_check(self):
        self.git(self.origin, "rm", "beta.py")
        self.commit("remove entry on main")
        self.assertIsNone(self.checks()["beta-launch"])

    def test_moving_protected_code_on_main_is_caught(self):
        self.git(self.origin, "mv", "elo_bot/features/tokens", "elo_bot/economy")
        self.commit("restructure")
        results = self.checks()
        self.assertIn("elo_bot/features/tokens/**", results["autofix-paths"])
        # Catch-alls that match nothing yet are not drift.
        self.assertNotIn("migrations", results["autofix-paths"])
        self.assertNotIn("env", results["autofix-paths"])

    def test_a_beta_login_that_reaches_production_is_caught(self):
        results = self.checks(probe=lambda python, uri: (False, "The identity has privileges outside elo_beta."))
        self.assertIn("not limited to elo_beta", results["beta-launch"])


class RecordTests(Repository):
    def test_a_defect_is_announced_once_kept_current_quietly_and_closed_when_fixed(self):
        """A database timeout words itself differently every cycle; each rewording must not message the owner."""
        failing = {"beta-launch": "entry missing", "autofix-paths": None}
        self.assertEqual(len(M["record"](self.state, "a" * 40, failing, 1)), 1)
        self.assertEqual(M["record"](self.state, "b" * 40, failing, 2), [])
        self.assertEqual(M["record"](self.state, "c" * 40, {**failing, "beta-launch": "timed out after 30 s"}, 3), [])
        self.assertEqual(json.loads((self.state / "kit-defects.json").read_text())["open"]["beta-launch"]["reason"],
                         "timed out after 30 s")
        closed = M["record"](self.state, "d" * 40, {"beta-launch": None, "autofix-paths": None}, 4)
        self.assertEqual(closed, ["FOLLOWUP_KIT_DEFECT_RESOLVED check=beta-launch main=dddddddddddd"])
        self.assertEqual(json.loads((self.state / "kit-defects.json").read_text())["open"], {})

    def test_the_watcher_runs_the_checks_only_when_main_moves(self):
        runs = []
        scope = M["due"].__globals__
        original = scope["run_checks"]
        probe = BETA_ONLY
        scope["run_checks"] = lambda *args: runs.append(1) or original(*args, probe, lambda token: ELO_BETA)
        self.addCleanup(scope.__setitem__, "run_checks", original)
        os.environ.update({"HELIO_BETA_ENTRY": "beta.py", "HELIO_AUTOFIX_DENY": ",".join(DENY)})
        self.addCleanup(lambda: [os.environ.pop(key, None) for key in ("HELIO_BETA_ENTRY", "HELIO_AUTOFIX_DENY")])
        M["due"](self.home, self.project, self.state)
        M["due"](self.home, self.project, self.state)
        self.assertEqual(len(runs), 1)
        self.git(self.origin, "commit", "--allow-empty", "-qm", "move main")
        probe = lambda python, uri: (False, "The identity has privileges outside elo_beta.")
        lines = M["due"](self.home, self.project, self.state)
        self.assertEqual(len(runs), 2)
        self.assertTrue(lines[0].startswith("FOLLOWUP_KIT_DEFECT check=beta-launch"))
        # An open defect is checked again every cycle, so fixing it closes the record without waiting for main.
        scope["run_checks"] = lambda *args: runs.append(1) or ("e" * 40, {"beta-launch": None, "autofix-paths": None})
        self.assertEqual(M["due"](self.home, self.project, self.state),
                         ["FOLLOWUP_KIT_DEFECT_RESOLVED check=beta-launch main=eeeeeeeeeeee"])
        self.assertEqual(len(runs), 3)


class DoctorTests(Repository):
    def test_open_defects_are_listed_for_the_owner(self):
        M["record"](self.state, "a" * 40, {"beta-launch": "entry missing"}, 1)
        doctor = runpy.run_path(str(ROOT / "scripts/helio_doctor.py"))
        report = doctor["snapshot"](self.home, processes=[])
        self.assertTrue(any(item.startswith("Kit defect beta-launch") and "entry missing" in item
                            for item in report["attention"]))


if __name__ == "__main__":
    unittest.main()
