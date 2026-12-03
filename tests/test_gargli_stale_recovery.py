"""A finished local check whose inputs changed is history, not a score for either tree."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import tempfile
import time
import unittest
from unittest.mock import patch

from gargli.history import HistoryError
from gargli.inputs import load
from gargli.service import Service


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "login"
GATE = """
import time
if Path(".hold").exists():
    Path(".started").touch()
    until = time.monotonic() + 6
    while Path(".hold").exists() and time.monotonic() < until:
        time.sleep(0.01)
"""


class StaleRecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "project"
        shutil.copytree(EXAMPLE, self.root)
        self.config = self.root / "gargli.json"
        self.runner = self.root / "checks" / "login_test.py"
        self.product = self.root / "product" / "login.py"
        self.runner.write_text(self.runner.read_text().replace("cases = []", GATE + "\ncases = []"))
        self.svc = Service(self.config, self.root / ".gargli" / "history.db")
        self.checklist = load(self.root / "checklist.json")

    def run_current(self, request):
        current = self.svc.snapshot()
        return self.svc.submit(current["contract"], current["snapshot"], request)

    def during_check(self, request, edit):
        hold, started = self.root / ".hold", self.root / ".started"
        hold.touch()
        started.unlink(missing_ok=True)
        with ThreadPoolExecutor(max_workers=1) as pool:
            running = pool.submit(self.run_current, request)
            try:
                until = time.monotonic() + 5
                while not started.exists() and not running.done() and time.monotonic() < until:
                    time.sleep(0.01)
                if running.done():
                    self.fail(f"Checker did not reach the gate: {running.result()}")
                self.assertTrue(started.exists())
                edit()
            finally:
                hold.unlink()
            return running.result(timeout=5)

    def edit_product(self):
        with self.product.open("a") as stream:
            stream.write("\n# edit\n")

    def test_finished_drift_then_new_stable_request_keeps_score_and_reservations_separate(self):
        good = self.product.read_text()
        self.product.write_text(good.replace('"401 Unauthorized", []', '"401 Unauthorized", [("Set-Cookie", "bad")]'))
        self.svc.register(self.checklist)
        first = self.run_current("baseline")
        self.assertEqual(first["current_verdict"], "CHANGES_REQUIRED")
        self.edit_product()

        def fix_while_running():
            self.product.write_text(good)
            inflight = self.svc.history.request_run(self.svc.task, "overlap")
            self.assertEqual(self.svc.status(inflight)["lineage_stop_reason"], "OUTCOME_UNKNOWN")
            with self.assertRaisesRegex(HistoryError, "OUTCOME_UNKNOWN"):
                self.run_current("parallel")

        stale = self.during_check("overlap", fix_while_running)
        self.assertEqual((stale["state"], stale["current_verdict"], stale["stop_reason"]),
                         ("FINISHED", "STALE", None))
        self.assertEqual(stale["next_action"], "resubmit_stable_snapshot")
        self.assertEqual(stale["result"]["issue"], "TARGET_CHANGED")
        self.assertEqual(stale["result"]["progress"]["best_run_id"], first["run_id"])
        self.assertEqual(stale["result"]["progress"]["stagnant_attempts"], 0)
        self.assertNotIn("checkpoint", stale["result"])
        current = self.svc.snapshot()
        self.assertEqual(current["snapshot_recovery"], stale["snapshot_recovery"])
        self.assertEqual(current["snapshot_recovery"]["snapshot"], current["snapshot"])
        with self.assertRaisesRegex(HistoryError, "REQUEST_CONFLICT"):
            self.run_current("overlap")
        with self.assertRaisesRegex(HistoryError, "RECOVERY_PARENT_CHANGED"):
            self.svc.history.begin(self.svc.task, current["contract"], "unsettled", current["snapshot"])
        fixed = self.run_current("stable")
        self.assertEqual((fixed["attempt"], fixed["current_verdict"], fixed["next_action"]), (3, "PASSED", "report"))
        self.assertEqual(fixed["result"]["progress"]["compared_to_run_id"], first["run_id"])
        self.assertEqual(fixed["time_budget"]["used_seconds"], 3 * fixed["seconds"])
        self.assertEqual(self.run_current("stable")["run_id"], fixed["run_id"])
        self.assertNotIn("snapshot_recovery", self.svc.snapshot())
        reread = self.svc.status(self.svc.history.request_run(self.svc.task, "overlap"))
        self.assertEqual(reread["result"], stale["result"])
        self.assertNotIn("snapshot_recovery", reread)
        self.assertEqual(reread["next_action"], "stop")

    def test_unsettled_sample_spends_nothing_and_two_consecutive_drifts_end_recovery(self):
        self.svc.register(self.checklist)
        one = self.during_check("moving", self.edit_product)
        current = self.svc.snapshot()
        self.assertEqual(one["next_action"], "resubmit_stable_snapshot")
        with patch("gargli.service.time.sleep", side_effect=lambda _: self.edit_product()):
            unstable = self.svc.submit(current["contract"], current["snapshot"], "unstable")
        self.assertEqual((unstable["state"], unstable["stop_reason"]), ("NOT_RUN", "TARGET_NOT_STABLE"))
        with self.assertRaisesRegex(HistoryError, "UNKNOWN_REQUEST"):
            self.svc.history.request_run(self.svc.task, "unstable")
        self.assertEqual(self.svc.snapshot()["time_budget"]["used_seconds"], one["seconds"])
        two = self.during_check("moving-again", self.edit_product)
        self.assertEqual((two["next_action"], two["stop_reason"], two["result"]["verdict"]), ("stop", "STALE", "STALE"))
        self.assertNotIn("snapshot_recovery", self.svc.snapshot())
        with self.assertRaisesRegex(HistoryError, "STALE"):
            self.run_current("third")

    def test_no_recovery_when_criteria_also_changed(self):
        self.svc.register(self.checklist)
        def change_criteria():
            self.edit_product()
            with self.runner.open("a") as stream:
                stream.write("\n# checker edit\n")
        run = self.during_check("changed", change_criteria)
        self.assertEqual(run["next_action"], "stop")
        self.assertEqual(run["result"]["issue"], "CHECKER_CHANGE_REVIEW_REQUIRED")
        self.assertNotIn("snapshot_recovery_allowed", run["result"])

    def test_missing_cases_cannot_start_a_recovery(self):
        self.runner.write_text(self.runner.read_text().replace("json.dumps({\"cases\": cases})", 'json.dumps({"cases": []})'))
        self.svc.register(self.checklist)
        missing = self.during_check("missing", self.edit_product)
        self.assertEqual((missing["next_action"], missing["stop_reason"]), ("stop", "STALE"))
        self.assertNotIn("snapshot_recovery_allowed", missing["result"])

    def test_already_measured_snapshot_cannot_be_advised_as_a_recovery(self):
        self.svc.register(self.checklist)
        first = self.run_current("initial")
        original = self.product.read_text()
        self.edit_product()
        moved = self.during_check("later", lambda: self.product.write_text(original))
        self.assertNotEqual(first["input_digest"], moved["input_digest"])
        self.assertTrue(moved["result"]["snapshot_recovery_allowed"])
        self.assertEqual(moved["next_action"], "stop")
        self.assertNotIn("snapshot_recovery", self.svc.snapshot())
        self.assertEqual(self.svc.history.latest(self.svc.task, first["contract_digest"])["attempt"], 2)

    def test_checker_fault_is_preserved_even_when_target_also_changes(self):
        self.runner.write_text(self.runner.read_text().replace(
            'print(json.dumps({"cases": cases}))',
            'print(json.dumps({"cases": [dict(case, status="UNVERIFIED", code="CHECKER_ERROR") '
            'for case in cases]}))'))
        self.svc.register(self.checklist)
        run = self.during_check("broken", self.edit_product)
        self.assertEqual(run["next_action"], "stop")
        self.assertEqual(run["stop_reason"], "CHECKER_REVIEW_REQUIRED")
        self.assertNotIn("snapshot_recovery", run)

    def test_no_recovery_when_attempt_limit_is_spent(self):
        cfg = load(self.config)
        cfg["repair"] = {"max_revisions": 0, "patience": 2}
        self.config.write_text(json.dumps(cfg))
        self.svc = Service(self.config, self.root / ".gargli" / "history.db")
        self.svc.register(self.checklist)
        run = self.during_check("last", self.edit_product)
        self.assertEqual((run["next_action"], run["stop_reason"]), ("stop", "REVISION_LIMIT"))
        self.assertNotIn("snapshot_recovery", self.svc.snapshot())
