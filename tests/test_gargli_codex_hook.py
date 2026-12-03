"""Exercise the Codex Stop protocol against an isolated project and actual QA history."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from gargli.codex_hook import stop_response
from gargli.service import Service, run_checker


class CodexStopTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fixture = Path(__file__).resolve().parents[1] / "examples" / "login"
        self.root = Path(tmp.name).resolve() / "login"
        shutil.copytree(fixture, self.root)
        self.config = self.root / "gargli.json"
        self.state = self.root / ".gargli" / "history.db"
        self.markers = self.state.parent / "codex-stop"
        self.service = Service(self.config, self.state)
        self.contract = self.service.register(json.loads((self.root / "checklist.json").read_text()))["contract"]
        self.event = {"hook_event_name": "Stop", "session_id": "session", "cwd": str(self.root),
                      "turn_id": "turn", "stop_hook_active": False}
        self.product = self.root / "product" / "login.py"

    def stop(self, **event):
        return stop_response(self.event | event, self.config, self.contract)

    def submit(self, request):
        return self.service.submit(self.contract, self.service.snapshot()["snapshot"], request)

    def test_no_run_nudge_is_durable_and_ignoring_it_is_bounded_across_sessions(self):
        old_db = self.state.read_bytes()
        first = self.stop()
        self.assertEqual(first["decision"], "block")
        self.assertIn("2 registered items", first["reason"])
        self.product.write_text(self.product.read_text() + "\n# fresh snapshot\n")
        self.assertIn("no new evidence", self.stop(stop_hook_active=True)["systemMessage"])
        self.assertNotIn("decision", self.stop(session_id="other", turn_id="later"))
        self.assertEqual(self.state.read_bytes(), old_db)
        [claim] = self.markers.iterdir()
        self.assertEqual(claim.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.markers.stat().st_mode & 0o777, 0o700)

    def test_revise_then_changed_target_nudge_then_pass(self):
        correct = self.product.read_text()
        self.product.write_text(correct.replace('"401 Unauthorized", []', '"401 Unauthorized", [("Set-Cookie", "bad")]'))
        failed = self.submit("first")
        nudge = self.stop(stop_hook_active=True)
        self.assertEqual(nudge["decision"], "block")
        self.assertIn(failed["run_id"], nudge["reason"])
        self.assertIn("repair_priority", nudge["reason"])
        count = sum(r["status"] == "PASS" for r in failed["result"]["items"])
        self.assertIn(f"{count}/2", nudge["reason"])
        self.assertNotIn("decision", self.stop())
        self.product.write_text(correct)
        self.assertIn("changed since", self.stop()["reason"])
        self.product.write_text(correct + "\n")
        self.assertNotIn("decision", self.stop())
        self.submit("fixed")
        self.assertIn("2/2", self.stop()["systemMessage"])

    def test_concurrent_stops_only_one_continuation(self):
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda i: self.stop(session_id=str(i)), range(5)))
        self.assertEqual(sum(item.get("decision") == "block" for item in results), 1)
        self.assertEqual(len(list(self.markers.iterdir())), 1)

    def test_no_steering_for_other_events_plan_and_projects(self):
        self.assertEqual(self.stop(hook_event_name="SubagentStop"), {})
        self.assertEqual(self.stop(permission_mode="plan"), {})
        self.assertEqual(self.stop(cwd=str(self.root.parent)), {})
        self.assertFalse(self.markers.exists())

    def test_unknown_reservation_blocks_even_after_edits(self):
        self.service.history.begin(self.service.task, self.contract, "pending", self.service.snapshot()["snapshot"])
        self.product.write_text(self.product.read_text() + "\n")
        self.assertIn("OUTCOME_UNKNOWN", self.stop()["systemMessage"])
        self.assertFalse(self.markers.exists())

    def test_confirmed_edit_during_local_check_nudges_once_for_exact_snapshot(self):
        def edit_before_return(*args, **kwargs):
            report = run_checker(*args, **kwargs)
            self.product.write_text(self.product.read_text() + "\n# concurrent edit\n")
            return report

        with patch("gargli.service.run_checker", side_effect=edit_before_return):
            stale = self.submit("overlap")
        self.assertEqual(stale["current_verdict"], "STALE")
        snapshot = self.service.snapshot()["snapshot"]
        nudge = self.stop()
        self.assertEqual(nudge["decision"], "block")
        self.assertIn(snapshot, nudge["reason"])
        self.assertIn(stale["run_id"], nudge["reason"])
        self.assertNotIn("decision", self.stop(session_id="another-session"))
        recovered = self.submit("after-writes-finished")
        self.assertEqual(recovered["current_verdict"], "PASSED")
        self.assertIn("2/2", self.stop()["systemMessage"])

    def test_changed_baseline_and_wrong_contract_stay_stopped(self):
        other = "c" * 64
        self.assertNotIn("decision", stop_response(self.event, self.config, other))
        checker = self.root / "checks" / "login_test.py"
        checker.write_text("raise AssertionError('hook must never run the checker')\n")
        self.assertNotIn("decision", self.stop())
        self.assertFalse(self.markers.exists())

    def test_product_edits_do_not_restart_a_terminal_verdict(self):
        raw = json.loads(self.config.read_text())
        raw["repair"] = {"max_revisions": 0}
        self.config.write_text(json.dumps(raw))
        self.service = Service(self.config, self.state)
        self.contract = self.service.register(json.loads((self.root / "checklist.json").read_text()),
                                              previous=self.contract, reason="no repair budget")["contract"]
        self.product.write_text(self.product.read_text().replace('"200 OK"', '"418 Bad"'))
        self.assertEqual(self.submit("bounded")["stop_reason"], "REVISION_LIMIT")
        self.product.write_text(self.product.read_text() + "\n")
        self.assertIn("REVISION_LIMIT", self.stop()["systemMessage"])
        self.assertFalse(self.markers.exists())

    def test_hook_binary_stdin_schema_and_private_state_failure(self):
        self.markers.symlink_to(self.root / "product", target_is_directory=True)
        cmd = [sys.executable, "-m", "gargli.codex_hook", "--config", str(self.config),
               "--contract", self.contract]
        before = sorted((self.root / "product").iterdir())
        for event in (json.dumps(self.event), "{}not-json"):
            with self.subTest(event=event):
                response = json.loads(subprocess.check_output(cmd, input=event, text=True))
                self.assertIn("systemMessage", response)
                self.assertNotIn("decision", response)
        self.assertEqual(sorted((self.root / "product").iterdir()), before)


if __name__ == "__main__":
    unittest.main()
