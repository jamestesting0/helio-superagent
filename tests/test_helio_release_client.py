"""Readiness observation never repeats a restart or overstates login evidence."""
import hermetic  # noqa: F401  # must precede anything that reads HOME or PATH
import runpy
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

M = runpy.run_path(str(Path(__file__).resolve().parent.parent / "scripts/helio_release_client.py"))


class ReadinessTests(unittest.TestCase):
    def test_restart_json_reconciles_later_login_with_immediate_inspection(self):
        observed = {"login_evidence": "observed", "login_observed_at": "2026-11-05T12:01:00Z",
                    "gateway_health": "connected", "observed_at": "2026-11-05T12:02:00Z"}
        immediate = {"status": "restarted", "bot_login_verified": False, "invocation": "run1"}
        out = io.StringIO()
        with patch.dict(M["main"].__globals__, {
            "exchange": lambda *a, **k: dict(immediate),
            "observe": lambda *a, **k: {"readiness": "login_observed", "observation": observed},
        }), patch.object(sys, "argv", ["helio", "restart", "--channel", "12345", "--message", "23456",
                                      "--revision", "a" * 40]), redirect_stdout(out):
            code = M["main"]()
        self.assertEqual(code, 0)
        result = json.loads(out.getvalue().split("\n", 1)[1])
        self.assertTrue(result["bot_login_verified"])
        for key in ("login_observed_at", "gateway_health", "observed_at"):
            self.assertEqual(result[key], observed[key])

    def test_status_reports_gateway_evidence_at_observation_time(self):
        for health, expected in (
            ("connected", "gateway connection open at 2026-11-05T12:02:00Z"),
            ("no_connection", "no gateway connection observed at 2026-11-05T12:02:00Z"),
            ("unavailable", "gateway health unverified"),
        ):
            with self.subTest(health=health):
                text = M["describe"]({"active": True, "gateway_health": health, "observed_at": "2026-11-05T12:02:00Z"})
                self.assertTrue(text.endswith(expected), text)

    def test_delayed_login_uses_only_readonly_requests(self):
        calls = []
        elapsed = [0]

        def exchange(request, **kwargs):
            calls.append(request)
            return {"invocation": "run1", "active": True, "phase": "running",
                    "login_evidence": "observed" if elapsed[0] >= 80 else "absent"}

        result = M["observe"]("run1", exchange_fn=exchange, clock=lambda: elapsed[0],
                              sleep=lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds))
        self.assertEqual(result["readiness"], "login_observed")
        self.assertEqual(elapsed[0], 80)
        self.assertEqual(len(calls), 9)
        self.assertTrue(all(c["action"] in ("wait", "inspect") for c in calls))
        self.assertEqual(calls[0]["action"], "wait")
        self.assertTrue(all(c == {"action": "inspect"} for c in calls[1:]))

    def test_observe_uses_broker_wait_chunks_and_falls_back_for_old_broker(self):
        elapsed = [0]
        calls = []

        def wait_exchange(request, **kwargs):
            calls.append(request)
            elapsed[0] += 25
            if len(calls) < 2:
                return {"readiness": "pending", "invocation": "run1", "phase": "running", "active": True}
            return {"readiness": "login_observed", "observation": {
                "invocation": "run1", "active": True, "phase": "running", "login_evidence": "observed"}}

        result = M["observe"]("run1", exchange_fn=wait_exchange, clock=lambda: elapsed[0],
                              sleep=lambda s: elapsed.__setitem__(0, elapsed[0] + s))
        self.assertEqual(result["readiness"], "login_observed")
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(c["action"] == "wait" for c in calls))

        # Older broker rejecting `wait` transparently falls back to `inspect`.
        fallback_calls = []
        def old_broker(request, **kwargs):
            fallback_calls.append(request["action"])
            if request["action"] == "wait":
                raise M["ReleaseError"]("unsupported action")
            return {"invocation": "run1", "active": True, "phase": "running", "login_evidence": "observed"}

        result = M["observe"]("run1", exchange_fn=old_broker, clock=lambda: 0, sleep=lambda s: None)
        self.assertEqual(result["readiness"], "login_observed")
        self.assertEqual(fallback_calls, ["wait", "inspect"])

    def test_version_uses_local_action_with_inspect_fallback(self):
        calls = []
        def fast(request, **kwargs):
            calls.append(request["action"])
            return {"broker_version": "0123456789abcdef"}
        self.assertEqual(M["version"](fast), "0123456789abcdef")
        self.assertEqual(calls, ["version"])

        calls.clear()
        def legacy(request, **kwargs):
            calls.append(request["action"])
            if request["action"] == "version":
                raise M["ReleaseError"]("unsupported action")
            return {"broker_version": "fedcba9876543210"}
        self.assertEqual(M["version"](legacy), "fedcba9876543210")
        self.assertEqual(calls, ["version", "inspect"])

    def test_restart_skips_observe_when_post_restart_inspection_already_proved_login(self):
        observed = {"login_evidence": "observed", "active": True, "login_observed_at": "2026-11-05T12:01:00Z",
                    "gateway_health": "connected", "observed_at": "2026-11-05T12:02:00Z"}
        immediate = {"status": "restarted", "bot_login_verified": True, "invocation": "run1", "observation": observed}
        observe_called = []
        out = io.StringIO()
        with patch.dict(M["main"].__globals__, {
            "exchange": lambda *a, **k: dict(immediate),
            "observe": lambda *a, **k: observe_called.append(a),
        }), patch.object(sys, "argv", ["helio", "restart", "--channel", "12345", "--message", "23456",
                                      "--revision", "a" * 40]), redirect_stdout(out):
            code = M["main"]()
        self.assertEqual(code, 0)
        self.assertEqual(observe_called, [])
        result = json.loads(out.getvalue().split("\n", 1)[1])
        self.assertTrue(result["bot_login_verified"])
        self.assertEqual(result["readiness"], "login_observed")

    def test_timeout_keeps_readiness_unverified(self):
        elapsed = [0]
        result = M["observe"]("run1", 20,
                              exchange_fn=lambda *a, **k: {"invocation": "run1", "active": True, "login_evidence": "absent"},
                              clock=lambda: elapsed[0],
                              sleep=lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds))
        self.assertEqual(result["readiness"], "unverified")
        self.assertEqual(elapsed[0], 20)

    def test_changed_invocation_stops_observing_approved_run(self):
        result = M["observe"]("run1", exchange_fn=lambda *a, **k: {
            "invocation": "run2", "active": True, "login_evidence": "observed"})
        self.assertEqual(result["readiness"], "invocation_changed")

    def test_status_does_not_call_checkout_the_running_revision(self):
        text = M["describe"]({"head": "a" * 40, "active": True, "login_evidence": "observed"})
        self.assertIn("running revision unverified", text)
        self.assertIn("gateway health unverified", text)


if __name__ == "__main__":
    unittest.main()
