"""Operator budget changes preserve the cost and identity of existing QA attempts."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from gargli.codex_hook import stop_response
from gargli.history import History, HistoryError
from gargli.mcp_tools import TOOLS, ToolSession


class TimeBudgetTests(unittest.TestCase):
    task = "integration"
    contract = "a" * 64

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.path = self.root / "history.db"
        self.history = History(self.path)
        self.history.register(self.task, self.contract, {"scope": "api"})

    def budget(self, task=None):
        return History(self.path, readonly=True).time_budget(task or self.task)

    def amendment(self, **overrides):
        fields = dict(contract=self.contract, expected_limit=3600, expected_used=0,
                      expected_revision=0, new_limit=4500, change_id="change-1", reason="reviewed capacity")
        return {**fields, **overrides}

    def begin(self, request, snapshot, seconds, **limits):
        return self.history.begin(self.task, self.contract, request, snapshot, seconds=seconds, **limits)

    def version(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("PRAGMA user_version").fetchone()[0]

    def race(self, *operations):
        gate = Barrier(len(operations), timeout=10)

        def invoke(operation):
            history = History(self.path)
            gate.wait()
            try:
                return operation(history)
            except HistoryError as exc:
                return exc

        with ThreadPoolExecutor(len(operations)) as pool:
            return list(pool.map(invoke, operations))

    def test_boundary_uses_existing_reservations_and_preserves_prior_receipts(self):
        receipts = []
        for attempt, seconds in enumerate((975, 975, 1590), 1):
            _, run = self.begin(f"r{attempt}", f"s{attempt}", seconds)
            receipts.append(self.history.finish(run["run_id"], {"verdict": "PASSED"}, failures=[]))
        old_contract = self.contract
        self.contract = "b" * 64
        self.history.register(self.task, self.contract, {"scope": "revised"}, previous=old_contract,
                              reason="operator reviewed the updated requirements")
        self.assertEqual(self.version(), 1)
        old_bytes = self.path.read_bytes()
        before = self.budget()
        self.assertEqual((before["max_seconds"], before["used_seconds"], before["remaining_seconds"]),
                         (3600, 3540, 60))
        self.assertEqual(before["last_run_id"], receipts[-1]["run_id"])
        self.assertEqual(before["changes"], [])
        self.assertEqual(self.path.read_bytes(), old_bytes)
        with self.assertRaises(HistoryError):
            self.history.set_time_budget(self.task, **self.amendment(expected_used=3540, contract=old_contract))
        self.assertEqual(self.version(), 1)
        self.assertEqual(self.budget(), before)

        first = self.history.set_time_budget(self.task, **self.amendment(expected_used=3540, new_limit=5129))
        self.assertGreater(self.version(), 1)
        with self.assertRaisesRegex(HistoryError, "TIME_BUDGET") as denial:
            self.begin("r4", "s4", 1590)
        self.assertEqual(denial.exception.details, dict(max_seconds=5129, used_seconds=3540,
                                                        remaining_seconds=1589, required_seconds=1590,
                                                        shortfall_seconds=1))
        with self.assertRaisesRegex(HistoryError, "UNKNOWN_REQUEST"):
            self.history.request_run(self.task, "r4")
        self.assertEqual(self.budget()["used_seconds"], 3540)
        exact = self.amendment(expected_revision=1, expected_limit=5129, expected_used=3540,
                               new_limit=5130, change_id="change-2")
        event = self.history.set_time_budget(self.task, **exact)
        started, run = self.begin("r4", "s4", 1590)
        self.assertTrue(started)
        dispatched, duplicate = self.begin("r4", "s4", 1590)
        self.assertFalse(dispatched)
        self.assertEqual(duplicate["run_id"], run["run_id"])
        # A repeated CLI invocation reads the committed event, even after usage changed.
        self.assertEqual(History(self.path).set_time_budget(self.task, **exact), event)
        budget = self.budget()
        self.assertEqual((budget["used_seconds"], budget["remaining_seconds"], budget["revision"]), (5130, 0, 2))
        self.assertEqual(budget["changes"], [first, event])
        self.assertEqual((event["old_limit"], event["new_limit"], event["used_seconds"], event["last_run_id"]),
                         (5129, 5130, 3540, receipts[-1]["run_id"]))
        self.assertEqual(event["reason"], exact["reason"])
        self.assertTrue(event["changed_at"])
        for i, receipt in enumerate(receipts, 1):
            self.assertEqual(self.history.request_run(self.task, f"r{i}"), receipt["run_id"])
            self.assertEqual(self.history.status(receipt["run_id"]), receipt)

    def test_initial_choice_is_retained_and_cannot_change_another_task(self):
        self.history.register("other", self.contract, {"scope": "api"})
        initial = self.history.set_time_budget(self.task, **self.amendment(new_limit=15))
        with self.assertRaisesRegex(HistoryError, "TIME_BUDGET"):
            self.begin("too-large", "s1", 16)
        _, run = self.begin("within-limit", "s2", 15)
        self.history.finish(run["run_id"], {"verdict": "PASSED"}, failures=[])
        for changes in ({"new_limit": 14}, {"expected_used": 0}, {"expected_revision": 0},
                        {"expected_limit": 3600}, {"reason": " "}, {"new_limit": True}):
            args = self.amendment(expected_revision=1, expected_limit=15, expected_used=15,
                                  new_limit=20, change_id="review-2")
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.history.set_time_budget(self.task, **{**args, **changes})
        self.assertEqual(self.budget()["changes"], [initial])
        other = self.budget("other")
        self.assertEqual((other["max_seconds"], other["used_seconds"], other["changes"]), (3600, 0, []))

    def test_duplicate_and_conflicting_concurrent_operator_changes(self):
        args = self.amendment()
        def same(history):
            return history.set_time_budget(self.task, **args)
        first, copy = self.race(same, same)
        self.assertIsInstance(first, dict)
        self.assertEqual(first, copy)
        with self.assertRaises(HistoryError):
            self.history.set_time_budget(self.task, **{**args, "reason": "different decision"})
        def raise_to(history, limit):
            return history.set_time_budget(self.task, **self.amendment(
                expected_revision=1, expected_limit=4500, new_limit=limit, change_id=f"review-{limit}"))
        outcomes = self.race(lambda h: raise_to(h, 4600), lambda h: raise_to(h, 4700))
        self.assertEqual(sum(isinstance(out, HistoryError) for out in outcomes), 1)
        self.assertEqual(self.budget()["revision"], 2)
        self.assertEqual(len(self.budget()["changes"]), 2)

    def test_concurrent_amendment_and_submission_observe_a_serial_order(self):
        self.history.set_time_budget(self.task, **self.amendment(new_limit=5))
        args = self.amendment(expected_limit=5, expected_revision=1, new_limit=10, change_id="raise")
        change, submit = self.race(lambda h: h.set_time_budget(self.task, **args),
                                   lambda h: h.begin(self.task, self.contract, "new", "s", seconds=10))
        self.assertIsInstance(change, dict)
        if isinstance(submit, HistoryError):
            self.assertEqual(submit.code, "TIME_BUDGET")
            self.assertEqual(self.budget()["used_seconds"], 0)
            submit = self.begin("new", "s", 10)
        self.assertTrue(submit[0])
        self.assertEqual(self.budget()["used_seconds"], 10)
        self.assertEqual(self.history.request_run(self.task, "new"), submit[1]["run_id"])

    def test_last_reservation_cannot_be_spent_twice(self):
        self.history.set_time_budget(self.task, **self.amendment(new_limit=10))
        def submit(history, request):
            dispatch, record = history.begin(self.task, self.contract, request, request, seconds=10)
            self.assertTrue(dispatch)
            history.finish(record["run_id"], {"verdict": "PASSED"}, failures=[])
            return record
        outcomes = self.race(lambda h: submit(h, "r1"), lambda h: submit(h, "r2"))
        errors = [o.code for o in outcomes if isinstance(o, HistoryError)]
        self.assertEqual(len(errors), 1)
        self.assertIn(errors[0], ("OUTCOME_UNKNOWN", "TIME_BUDGET"))
        budget = self.budget()
        self.assertEqual((budget["used_seconds"], budget["remaining_seconds"]), (10, 0))

    def test_interruption_before_commit_rolls_back_cap_audit_and_schema_change(self):
        class InterruptedHistory(History):
            @contextmanager
            def _write(self):
                with super()._write() as db:
                    yield db
                    raise RuntimeError("interrupted before commit")

        before = self.budget()
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            InterruptedHistory(self.path).set_time_budget(self.task, **self.amendment())
        self.assertEqual(self.version(), 1)
        self.assertEqual(self.budget(), before)

    def test_already_open_v1_writer_cannot_reserve_without_the_current_revision(self):
        with closing(sqlite3.connect(self.path)) as old:
            self.assertEqual(old.execute("PRAGMA user_version").fetchone()[0], 1)
            self.history.set_time_budget(self.task, **self.amendment(new_limit=10))
            # Equivalent to the v1 writer's INSERT, which did not include a budget revision.
            with self.assertRaisesRegex(sqlite3.IntegrityError, "STALE_BUDGET_REVISION"), old:
                old.execute("""INSERT INTO runs
                    (run_id,lineage,contract_digest,input_digest,attempt,state,started_at,
                     failures,stop_reason,calls,seconds) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                            ("older-writer", self.task, self.contract, "s1", 1, "OUTCOME_UNKNOWN",
                             "2026-01-01T00:00:00Z", "[]", "OUTCOME_UNKNOWN", 1, 11))
        self.assertEqual(self.budget()["used_seconds"], 0)
        self.assertTrue(self.begin("current-writer", "s1", 10)[0])

    def test_raise_preserves_other_hard_stops(self):
        for task, max_calls, expected in (("calls", 1, "CALL_BUDGET"), ("pending", 256, "OUTCOME_UNKNOWN")):
            with self.subTest(task=task):
                self.history.register(task, self.contract, {"scope": "api"})
                _, run = self.history.begin(task, self.contract, "r1", "s1", seconds=2, max_calls=max_calls)
                if task == "calls":
                    self.history.finish(run["run_id"], {}, failures=[("a", "checker/1", "FAIL")])
                self.assertEqual(self.history.lineage_stop(task), expected)
                if task == "pending":
                    prior = self.budget(task)
                    with self.assertRaisesRegex(HistoryError, "OUTCOME_UNKNOWN"):
                        self.history.set_time_budget(task, **self.amendment(expected_used=2))
                    self.assertEqual(self.budget(task), prior)
                else:
                    self.history.set_time_budget(task, **self.amendment(expected_used=2))
                self.assertEqual(self.history.lineage_stop(task), expected)
                with self.assertRaisesRegex(HistoryError, expected):
                    self.history.begin(task, self.contract, "r2", "s2", seconds=1)
                self.assertEqual(self.budget(task)["used_seconds"], 2)


class TimeBudgetInterfaceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "sample"
        shutil.copytree(Path(__file__).resolve().parents[1] / "examples/login", self.root)
        self.config = self.root / "gargli.json"
        self.session = ToolSession(self.config)
        registered = self.session.call("gargli_register", {"checklist": json.loads(
            (self.root / "checklist.json").read_text())})
        self.contract = registered["contract"]
        self.snapshot = registered["snapshot"]
        self.state = self.root / ".gargli/history.db"

    def cli(self, *args):
        command = [sys.executable, "-B", "-m", "gargli", "--config", str(self.config), *args]
        result = subprocess.run(command, text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_operator_cli_and_live_mcp_share_the_reviewed_budget(self):
        write_args = ["--contract", self.contract, "--expect-limit", "3600", "--expect-used", "0",
                      "--expect-revision", "0", "--limit", "10", "--reason", "ten seconds for the fixture",
                      "--change-id", "initial-budget"]
        self.assertEqual(self.cli("time-budget")["max_seconds"], 3600)
        receipt = self.cli("set-time-budget", *write_args)
        self.assertEqual(self.cli("set-time-budget", *write_args), receipt)
        self.assertCountEqual([tool["name"] for tool in TOOLS], ["gargli_register", "gargli_submit", "gargli_status"])
        with self.assertRaises(ValueError):
            self.session.call("gargli_set_time_budget", {"limit": 9999})
        with self.assertRaises(ValueError):
            self.session.call("gargli_submit", {"contract": self.contract, "snapshot": self.snapshot,
                                               "request_id": "r", "max_seconds": 9999})
        product = self.root / "product/login.py"
        correct = product.read_text()
        product.write_text(correct.replace('"401 Unauthorized", []', '"401 Unauthorized", [("Set-Cookie", "bad")]'))
        snap = self.session.call("gargli_status", {})
        failed = self.session.call("gargli_submit", {"contract": self.contract, "snapshot": snap["snapshot"],
                                                    "request_id": "regression"})
        self.assertEqual(failed["stop_reason"], "TIME_BUDGET")
        hook_event = {"hook_event_name": "Stop", "session_id": "budget-session", "cwd": str(self.root),
                      "turn_id": "turn", "stop_hook_active": False}
        stopped = stop_response(hook_event, self.config, self.contract)
        self.assertNotIn("decision", stopped)
        self.assertEqual(self.cli("time-budget")["max_seconds"], 10)
        self.cli("set-time-budget", "--contract", self.contract, "--expect-limit", "10", "--expect-used", "10",
                 "--expect-revision", "1", "--limit", "19", "--reason", "partial increase",
                 "--change-id", "partial-budget")
        self.assertEqual(self.session.call("gargli_status", {"run_id": failed["run_id"]})["next_action"], "stop")
        self.assertNotIn("decision", stop_response(hook_event, self.config, self.contract))
        self.cli("set-time-budget", "--contract", self.contract, "--expect-limit", "19", "--expect-used", "10",
                 "--expect-revision", "2", "--limit", "20", "--reason", "one more fixture check",
                 "--change-id", "increase-budget")
        history = History(self.state, readonly=True)
        self.assertEqual(history.status(failed["run_id"])["stop_reason"], "TIME_BUDGET")
        status = self.session.call("gargli_status", {"run_id": failed["run_id"]})
        self.assertEqual(status["next_action"], "revise")
        self.assertEqual(stop_response(hook_event, self.config, self.contract)["decision"], "block")
        self.assertEqual(self.cli("time-budget")["used_seconds"], 10)
        product.write_text(correct)
        snap = self.session.call("gargli_status", {})
        passed = self.session.call("gargli_submit", {"contract": self.contract, "snapshot": snap["snapshot"],
                                                    "request_id": "fixed"})
        self.assertEqual((passed["next_action"], passed["current_verdict"]), ("report", "PASSED"))
        self.assertEqual(self.cli("time-budget")["remaining_seconds"], 0)
