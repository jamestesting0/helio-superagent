"""Concurrent and replayed lifecycle requests use one durable host admission."""
import hermetic  # noqa: F401
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import runpy
import subprocess
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
MODULE = runpy.run_path(str(ROOT / "scripts/helio_workspace.py"))
Workspace = MODULE["Workspace"]
Observation = MODULE["Observation"]
HOST = Workspace.action.__globals__
OWNER = "12345"
WORKSPACE = (123, "456", "boot")


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.workspace = Workspace(self.root)
        self.seen = Observation("stopped")
        self.entered = Event()
        self.release = Event()
        self.effects = []
        self.addCleanup(self.release.set)
        observation = patch.dict(HOST, {"observe": lambda: self.seen})
        observation.start()
        self.addCleanup(observation.stop)

    def dispatch(self, value):
        self.effects.append(value)
        self.entered.set()
        if not self.release.wait(5):
            raise AssertionError("The competing requests did not return while dispatch was in progress")

    def test_overlapping_commands_return_progress_and_never_dispatch_later(self):
        for winner in ("start", "stop"):
            with self.subTest(winner=winner):
                self.entered.clear()
                self.release.clear()
                self.effects.clear()
                self.seen = Observation("stopped") if winner == "start" else Observation("running", WORKSPACE, "pane:50")
                revision = self.workspace.status()["revision"]
                contender = Workspace(self.root)
                with (patch.dict(HOST, {"desktop_start": self.dispatch}),
                      patch.object(Workspace, "stop", side_effect=self.dispatch),
                      ThreadPoolExecutor() as pool):
                    first = pool.submit(self.workspace.action, winner, OWNER, f"{winner}-first", revision)
                    try:
                        self.assertTrue(self.entered.wait(5))
                        for action in ("start", "stop"):
                            self.assertEqual(contender.action(action, OWNER, f"{winner}-{action}-busy", revision), f"busy-{winner}")
                        self.assertEqual(contender.status()["state"], {"start": "starting", "stop": "stopping"}[winner])
                    finally:
                        self.release.set()
                    self.assertEqual(first.result(timeout=5), f"{winner}-pending")
                    if winner == "start":
                        contender.begin_launcher("start", self.effects[0])
                        with contender.database() as db:
                            pid = tuple(MODULE["json"].loads(contender.active(db)["launcher"]))
                        self.seen = Observation("running", pid, "pane:55")
                        self.assertEqual(contender.status()["state"], "running")
                    else:
                        self.seen = Observation("stopped")
                        with patch.dict(HOST, {"alive": lambda _: False}), patch.object(MODULE["subprocess"], "run") as run:
                            run.return_value.stdout = ""
                            self.assertEqual(contender.status()["state"], "stopped")
                    self.assertEqual(contender.action("start", OWNER, f"{winner}-start-busy", revision), f"busy-{winner}")
                    self.assertEqual(len(self.effects), 1)

    def test_expired_ticket_cannot_consume_a_newer_workspace_claim(self):
        tickets = []
        with patch.dict(HOST, {"desktop_start": tickets.append}), patch.object(MODULE["time"], "time", return_value=100) as clock:
            self.assertEqual(self.workspace.action("start", OWNER, "old"), "start-pending")
            clock.return_value = 200
            restarted = Workspace(self.root)
            self.assertEqual(restarted.status(OWNER)["last"], "desktop-unavailable")
            self.assertEqual(restarted.action("start", OWNER, "new"), "start-pending")
            with self.assertRaises(MODULE["WorkspaceError"]):
                restarted.begin_launcher("start", tickets[0])
            restarted.begin_launcher("start", tickets[1])
            with self.assertRaises(MODULE["WorkspaceError"]):
                restarted.begin_launcher("start", tickets[1])

    def test_replaced_workspace_rejects_an_existing_stop_confirmation(self):
        self.seen = Observation("running", WORKSPACE, "pane:1")
        preview = self.workspace.status()["revision"]
        self.seen = Observation("running", (WORKSPACE[0], "999", WORKSPACE[2]), "pane:1")
        with patch.object(Workspace, "stop") as stop:
            self.assertEqual(self.workspace.action("stop", OWNER, "stale", preview), "changed")
            stop.assert_not_called()

    def test_local_launcher_can_start_after_verified_cleanup_without_a_discord_read(self):
        self.seen = Observation("running", WORKSPACE, "pane:1")
        revision = self.workspace.status()["revision"]
        with patch.object(Workspace, "stop"):
            self.assertEqual(self.workspace.action("stop", OWNER, "closed", revision), "stop-pending")

        restarted = Workspace(self.root)
        with patch.dict(HOST, {"alive": lambda _: False}):
            restarted.begin_launcher("shell")
        with restarted.database() as db:
            self.assertEqual(restarted.active(db)["phase"], "local-shell")
            self.assertEqual(db.execute("SELECT outcome FROM workspace_operations WHERE id='closed'").fetchone()[0],
                             "stopped")

    def test_restart_waits_for_the_replacement_lead_before_admitting_a_stop(self):
        self.seen = Observation("running", WORKSPACE, "old:pane:50")
        previous = self.workspace.status()["revision"]
        with self.workspace.admission(), self.workspace.database() as db:
            self.workspace.begin_restart(db, self.seen)

        self.assertEqual(self.workspace.status()["state"], "starting")
        self.assertEqual(self.workspace.action("stop", OWNER, "during", previous), "busy-start")
        self.seen = Observation("running", WORKSPACE, "new:pane:51")
        self.assertEqual(self.workspace.status()["state"], "running")
        self.assertEqual(self.workspace.action("stop", OWNER, "old-confirmation", previous), "changed")

    def test_warm_start_waits_for_the_lead_in_its_own_pane(self):
        self.seen = Observation("idle", WORKSPACE)
        commands = []

        def herdr(*args):
            if args[0] == "tab":
                return {"root_pane": {"pane_id": "w1:p2"}}
            return {"process_info": {"shell_pid": 12, "foreground_processes": [{"pid": 12}]}}

        def dispatch(argv):
            commands.append(argv[-1])
            return subprocess.CompletedProcess(argv, 0, "", "")

        with patch.dict(HOST, {"herdr": herdr, "runtime_command": dispatch}):
            self.assertEqual(self.workspace.action("start", OWNER, "warm"), "start-pending")
            self.seen = Observation("running", WORKSPACE, "other", pane="w1:p1")
            self.assertEqual(self.workspace.status()["state"], "starting")
            self.seen = Observation("running", WORKSPACE, "verified", pane="w1:p2")
            self.assertEqual(self.workspace.status()["state"], "running")
            self.assertEqual(self.workspace.action("start", OWNER, "warm"), "running")
            self.assertEqual(commands, ["helio start"])

    def test_observe_reports_starting_when_pane_has_only_shell_and_lead_lock_is_held(self):
        # Gate review: when lead pane exists with only its shell_pid while helio start holds lead.lock,
        # observe() must still report "starting", never "idle".
        import fcntl, os, types
        scope = self.root / "cgroup.procs"
        scope.write_text("999999\n")
        payload = MODULE["json"].dumps({
            "pane": "w1:p1", "generation": "gen1",
            "info": {"shell_pid": 42, "foreground_processes": [{"pid": 42, "argv": ["-bash"]}]},
            "locked": True,
        })
        proc_result = subprocess.CompletedProcess(["nsenter"], 0, payload, "")
        real_read_bytes = Path.read_bytes
        real_stat = Path.stat
        fake_cmd = b"\0".join([b"/usr/bin/python3", b"-I", os.fsencode(HOST["LAUNCHER"]), b"--start", b""])
        def fake_read_bytes(p):
            return fake_cmd if str(p) == "/proc/999999/cmdline" else real_read_bytes(p)
        def fake_stat(p, *a, **k):
            return types.SimpleNamespace(st_uid=0) if str(p) == "/proc/999999" else real_stat(p, *a, **k)
        with (patch.dict(HOST, {
                "SCOPE": scope,
                "process": lambda pid: WORKSPACE,
                "runtime_command": lambda argv, **kw: proc_result,
              }), patch.object(Path, "read_bytes", fake_read_bytes), patch.object(Path, "stat", fake_stat)):
            obs = MODULE["observe"]()
        self.assertEqual(obs.state, "starting")
        self.assertEqual(obs.lead, "gen1")
        # Also verify OBSERVE_SCRIPT itself checks lead.lock even when pane info is present.
        state_dir = self.root / "state"
        state_dir.mkdir()
        (state_dir / "lead-pane").write_text("w1:p1\n")
        (state_dir / "lead-start.json").write_text('{"at":"2026-12-15"}\n')
        fake_herdr = self.root / "fake-herdr"
        fake_herdr.write_text(
            "#!/usr/bin/env python3\nimport json, sys\n"
            "if sys.argv[2] == 'list': print(json.dumps({'result': {'panes': [{'pane_id': 'w1:p1'}]}}))\n"
            "else: print(json.dumps({'result': {'process_info': {'shell_pid': 42, 'foreground_processes': [{'pid': 42, 'argv': ['-bash']}]}}}))\n"
        )
        fake_herdr.chmod(0o755)
        script = (HOST["OBSERVE_SCRIPT"]
                  .replace("/home/james/.local/bin/herdr", str(fake_herdr))
                  .replace("/home/james/.dori/elobot/state", str(state_dir)))
        with (state_dir / "lead.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            out = subprocess.run([__import__("sys").executable, "-I", "-B", "-c", script],
                                 capture_output=True, text=True, check=True)
        parsed = MODULE["json"].loads(out.stdout)
        self.assertIsInstance(parsed["info"], dict)
        self.assertTrue(parsed["locked"])
        # Symlinks and FIFOs in agent-owned state_dir are safely ignored without blocking.
        outside = self.root / "secret.txt"
        outside.write_text("w9:p9\n")
        (state_dir / "lead-pane").unlink()
        (state_dir / "lead-pane").symlink_to(outside)
        out2 = subprocess.run([__import__("sys").executable, "-I", "-B", "-c", script],
                              capture_output=True, text=True, check=True)
        self.assertEqual(MODULE["json"].loads(out2.stdout)["pane"], "")

    def test_observe_recognizes_standalone_omo_and_ignores_bundled_helpers(self):
        import os, types
        scope = self.root / "cgroup.procs"
        scope.write_text("999999\n")
        fake_cmd = b"\0".join([b"/usr/bin/python3", b"-I", os.fsencode(HOST["LAUNCHER"]), b"--start", b""])
        real_read_bytes, real_stat = Path.read_bytes, Path.stat
        def fake_read_bytes(p):
            return fake_cmd if str(p) == "/proc/999999/cmdline" else real_read_bytes(p)
        def fake_stat(p, *a, **k):
            return types.SimpleNamespace(st_uid=0) if str(p) == "/proc/999999" else real_stat(p, *a, **k)

        def run_observe(foreground):
            payload = MODULE["json"].dumps({
                "pane": "w1:p1", "generation": "gen1",
                "info": {"shell_pid": 42, "foreground_processes": foreground},
                "locked": None,
            })
            proc_result = subprocess.CompletedProcess(["nsenter"], 0, payload, "")
            with (patch.dict(HOST, {
                    "SCOPE": scope,
                    "process": lambda pid: WORKSPACE,
                    "runtime_command": lambda argv, **kw: proc_result,
                  }), patch.object(Path, "read_bytes", fake_read_bytes), patch.object(Path, "stat", fake_stat)):
                return MODULE["observe"]()

        # Standalone omo alongside its bundled ast-grep-mcp and internal bootstrap helpers counts as one running lead.
        obs = run_observe([
            {"pid": 100, "argv": ["/home/james/.omo/binary-runtime/5.1.201/omo", "--session-id", "sid-1", "--no-ask-user"]},
            {"pid": 101, "argv": ["/home/james/.omo/binary-runtime/5.1.201/omo",
                                  "/home/james/.omo/binary-runtime/5.1.201/plugin/runtime/ast-grep-mcp/cli.js", "mcp"]},
            {"pid": 102, "argv": ["/home/james/.omo/binary-runtime/5.1.201/omo", "__device-service-bootstrap", "--json"]},
            {"pid": 103, "argv": ["/home/james/.omo/binary-runtime/5.1.201/omo", "-e", "console.log(1)"]},
        ])
        self.assertEqual(obs.state, "running")
        self.assertEqual(obs.lead, "gen1:w1:p1:100")

        # Legacy Bun/senpi cli.js remains supported.
        legacy = run_observe([
            {"pid": 104, "argv": ["bun", "/home/james/.bun/install/global/node_modules/@code-yeongyu/senpi/dist/bundle/cli.js", "--session-id", "sid-2"]},
        ])
        self.assertEqual(legacy.state, "running")
        self.assertEqual(legacy.lead, "gen1:w1:p1:104")

        # Non-session omo CLI commands in the lead pane are unverified, never a running lead.
        for bad_argv in (
            ["/home/james/.local/bin/omo", "doctor"],
            ["/home/james/.local/bin/omo", "update"],
            ["/home/james/.local/bin/omo", "--version"],
            ["/home/james/.omo/binary-runtime/5.1.201/omo", "/path/to/helper.js"],
        ):
            with self.subTest(bad_argv=bad_argv):
                bad = run_observe([{"pid": 105, "argv": bad_argv}])
                self.assertEqual(bad.state, "unavailable")

        # Verify OBSERVE_SCRIPT itself skips lead.lock when standalone omo runs alongside its MCP helper.
        state_dir = self.root / "standalone-state"
        state_dir.mkdir()
        (state_dir / "lead-pane").write_text("w1:p1\n")
        (state_dir / "lead-start.json").write_text('{"at":"2026-12-28"}\n')
        fake_herdr = self.root / "fake-herdr-standalone"
        fake_herdr.write_text(
            "#!/usr/bin/env python3\nimport json, sys\n"
            "if sys.argv[2] == 'list': print(json.dumps({'result': {'panes': [{'pane_id': 'w1:p1'}]}}))\n"
            "else: print(json.dumps({'result': {'process_info': {'shell_pid': 42, 'foreground_processes': ["
            "{'pid': 100, 'argv': ['/home/james/.omo/binary-runtime/5.1.201/omo', '--session-id', 'sid-1']},"
            "{'pid': 101, 'argv': ['/home/james/.omo/binary-runtime/5.1.201/omo', '/home/james/.omo/binary-runtime/5.1.201/plugin/runtime/ast-grep-mcp/cli.js', 'mcp']}"
            "]}}}))\n"
        )
        fake_herdr.chmod(0o755)
        script = (HOST["OBSERVE_SCRIPT"]
                  .replace("/home/james/.local/bin/herdr", str(fake_herdr))
                  .replace("/home/james/.dori/elobot/state", str(state_dir)))
        out = subprocess.run([__import__("sys").executable, "-I", "-B", "-c", script],
                             capture_output=True, text=True, check=True)
        parsed = MODULE["json"].loads(out.stdout)
        self.assertIsNone(parsed["locked"])


class AutomationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workspace = Workspace(Path(directory.name))
        self.automation = MODULE["Automation"](self.workspace)
        self.values = {"HELIO_WORKSPACE_MODE": "automatic", "HELIO_IDLE_HOURS": "8"}
        self.seen = Observation("running", WORKSPACE, "lead", pane="one")
        self.now = 0
        self.actions = []
        self.probe = ("", "one")
        self.workspace.action = lambda *args: self.actions.append(args) or "stop-pending"
        self.automation.probe = lambda _: self.probe
        observed = patch.dict(HOST, {"observe": lambda: self.seen})
        observed.start()
        self.addCleanup(observed.stop)
        clock = patch.object(HOST["time"], "clock_gettime", side_effect=lambda _: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def advance(self, minutes):
        for _ in range(minutes):
            self.automation.tick(self.values, "revision")
            self.now += 60

    def test_observation_never_stops_and_work_restarts_the_idle_window(self):
        self.advance(1)
        self.automation.idle_since -= 8 * 3600
        self.advance(1)
        self.assertIn("ready to sleep", self.automation.note)
        self.assertEqual(self.actions, [])
        self.values["HELIO_AUTO_STOP"] = "enabled"
        self.probe = ("jobs", "one")
        self.advance(1)
        self.probe = ("", "two")
        self.advance(1)
        self.automation.idle_since -= 8 * 3600 - 120
        self.advance(1)
        self.assertEqual(self.actions, [])
        self.advance(1)
        self.assertEqual([a[0] for a in self.actions], ["stop"])

    def test_manual_stop_survives_broker_restart_and_overrides_wake(self):
        with self.workspace.database() as db:
            db.execute("INSERT INTO workspace_operations VALUES ('m','owner','stop','','stopped','workspace',NULL,NULL,0)")
        self.seen = Observation("stopped")
        self.assertFalse(MODULE["Automation"](self.workspace).wake("42", "revision"))
        self.values["HELIO_WORKSPACE_MODE"] = "always"
        self.advance(1)
        self.assertEqual(self.actions, [])

    def test_changed_session_during_final_check_cancels_shutdown(self):
        self.values["HELIO_AUTO_STOP"] = "enabled"
        self.advance(1)
        self.automation.idle_since -= 8 * 3600
        with patch.object(self.automation, "probe", side_effect=[("", "one"), ("session", "two")]):
            self.advance(1)
        self.assertEqual(self.actions, [])
