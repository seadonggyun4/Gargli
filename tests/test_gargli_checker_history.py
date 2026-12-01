"""Operator revisions following a recorded checker fault, including legacy contracts."""
from pathlib import Path
import tempfile
import unittest

from gargli.history import History, HistoryError


class CheckerReviewHistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.history = History(Path(temp.name) / "history.db")
        self.history.register("task", "original", {"scope": "original"})
        _, run = self.history.begin("task", "original", "request-1", "initial")
        self.run_id = run["run_id"]

    def finish(self, checkers, *, changed_head=False, uncertain=False):
        result = {
            "verdict": "STALE" if changed_head else "BLOCKED",
            "issue": "CONTRACT_CHANGED" if changed_head else "CHECKER_REVIEW_REQUIRED",
            "receipts": {name: {"checker_input_digest": digest} for name, digest in checkers.items()},
        }
        return self.history.finish(self.run_id, result, uncertain=uncertain,
                                   failures=[("item", "grader", "CHECKER_ERROR")])

    def revise(self, previous, head, digests):
        self.history.register("task", head, {"scope": head}, previous=previous,
                              reason="operator reviewed the changed inputs", checker_digests=digests)

    def test_each_faulty_checker_requires_changed_inputs_and_preserves_its_receipt(self):
        old = {"schema": "before-schema", "browser": "before-browser"}
        receipt = self.finish(old)
        self.assertEqual(receipt["stop_reason"], "CHECKER_REVIEW_REQUIRED")
        for digests in ({}, dict(old, unrelated="new"), dict(old, browser="after-browser"),
                        {"browser": "after-browser"}):
            with self.subTest(digests=digests), self.assertRaisesRegex(HistoryError, "CHECKER_REVIEW_REQUIRED"):
                self.revise("original", "reviewed", digests)
            self.assertEqual(self.history.contract("task")[0], "original")
        self.revise("original", "reviewed", {"schema": "after-schema", "browser": "after-browser"})
        self.assertIsNone(self.history.lineage_stop("task"))
        with self.assertRaisesRegex(HistoryError, "CHECKER_REVIEW_REQUIRED"):
            self.revise("reviewed", "unrelated-change", old)
        self.assertEqual(self.history.status(self.run_id), receipt)
        self.assertTrue(self.history.begin("task", "reviewed", "second", "corrected")[0])

    def test_revision_during_execution_does_not_acknowledge_a_later_fault(self):
        fixed = {"grader": "new-grader"}
        self.revise("original", "intermediate", fixed)
        receipt = self.finish({"grader": "original-grader"}, changed_head=True)
        self.assertEqual(receipt["result"]["verdict"], "STALE")
        # Reopening the intervening contract does not record an operator review.
        self.history.register("task", "intermediate", {"scope": "intermediate"})
        with self.assertRaisesRegex(HistoryError, "CHECKER_REVIEW_REQUIRED"):
            self.history.begin("task", "intermediate", "second", "changed")
        self.revise("intermediate", "intermediate", fixed)
        self.assertIsNone(self.history.lineage_stop("task"))
        self.assertEqual(self.history.status(self.run_id)["stop_reason"], "CHECKER_REVIEW_REQUIRED")
        self.assertTrue(self.history.begin("task", "intermediate", "second", "changed")[0])

    def test_uncertain_dispatch_cannot_be_cleared_by_checker_review(self):
        self.finish({"grader": "before"}, uncertain=True)
        self.revise("original", "reviewed", {"grader": "after"})
        self.assertEqual(self.history.lineage_stop("task"), "OUTCOME_UNKNOWN")
        with self.assertRaisesRegex(HistoryError, "OUTCOME_UNKNOWN"):
            self.history.begin("task", "reviewed", "second", "new-target")

    def test_declared_checker_dependencies_cannot_be_replaced_to_clear_a_stop(self):
        result = {"issue": "CHECKER_REVIEW_REQUIRED", "receipts": {
            "grader": {"checker_input_digest": "original", "checker_review_files": ["checks/parser.py"]},
        }}
        self.history.finish(self.run_id, result, failures=[("item", "grader", "CHECKER_ERROR")])
        args = dict(previous="original", reason="reviewed checker", checker_digests={"grader": "changed"})
        for files in ([], ["checks/other.py"], ["checks/other.py", "checks/parser.py"]):
            with self.subTest(files=files), self.assertRaisesRegex(HistoryError, "CHECKER_REVIEW_REQUIRED"):
                self.history.register("task", "fixed", {"scope": "fixed"},
                                      checker_review_files={"grader": files}, **args)
        self.history.register("task", "fixed", {"scope": "fixed"},
                              checker_review_files={"grader": ["checks/parser.py"]}, **args)
        self.assertIsNone(self.history.lineage_stop("task"))
