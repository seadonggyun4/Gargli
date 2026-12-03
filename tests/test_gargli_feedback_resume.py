"""Operator review of newly measured feedback preserves the original scoped design contract."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gargli import inputs, progress
from gargli.history import History, HistoryError
from test_gargli_design_recovery import PAGES, rows


class FeedbackResumeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "qa.db"
        self.db = History(self.path)
        self.task = "scope"
        self.frozen = {"checklist": {"items": [{"id": r["id"]} for r in rows(0, [1] * 5)]},
                       "design_cases": [{"id": k, "reference": v} for k, v in PAGES.items()],
                       "repair_policy": progress.repair_policy({"max_revisions": 6}, scoped_design=True)}
        self.head = inputs.digest(self.frozen)
        self.db.register(self.task, self.head, self.frozen)
        self.failures = [("print", "gargli-design@1", "DESIGN_MISMATCH")]

    def run_case(self, attempt, passes, distances, *, max_seconds=3600, new_feedback=False):
        source = f"snapshot-{attempt}"
        _, run = self.db.begin(self.task, self.head, f"request-{attempt}", source,
                               calls=1, seconds=10, max_seconds=max_seconds)
        result = {"verdict": "CHANGES_REQUIRED", "issue": None, "snapshot": source, "observed_after": source,
                  "items": rows(passes, distances)}
        if new_feedback:
            result["design_feedback_revision"] = 1
        return self.db.finish(run["run_id"], result, failures=self.failures)

    def stop(self, **limits):
        self.run_case(1, 7, [.3, .3, .5, .5, .5], **limits)
        self.run_case(2, 15, [.4, .4, .6, .4, .3])
        self.run_case(3, 15, [.5, .5, .35, .25, .005])
        last = self.run_case(4, 15, [.5, .5, .35, .25, .005])
        self.assertEqual(last["stop_reason"], "NO_PROGRESS")
        self.keys = (self.task, self.head, last["run_id"], last["input_digest"], "Reviewed new image observations")
        return last

    def diagnostic(self):
        # These tests isolate admission; the evidence projector is independently tested with real images.
        return patch("gargli.guidance.design_repair_evidence", return_value={
            "regions": [{"item": "design:invoice", "densest_patches": [{"x": 10, "y": 20}]}]})

    def test_review_is_readonly_exact_and_only_releases_one_stop(self):
        last = self.stop()
        with self.diagnostic() as project:
            before = self.path.read_bytes()
            proposal = History(self.path, readonly=True).resume_feedback(*self.keys)
            self.assertEqual(project.call_args.args[1]["snapshot"], "snapshot-3")
            self.assertEqual(before, self.path.read_bytes())
            self.assertEqual(proposal["remaining_revisions"], 3)
            self.assertEqual(proposal["stagnant_attempts"], 2)
            self.assertEqual(len(proposal["protected_items"]), 16)
            with self.assertRaisesRegex(HistoryError, "FEEDBACK_REVIEW_DIGEST_MISMATCH"):
                self.db.resume_feedback(*self.keys, approved="wrong")
            with self.assertRaisesRegex(HistoryError, "READ_ONLY_HISTORY"):
                History(self.path, readonly=True).resume_feedback(*self.keys, approved=proposal["review_sha256"])
            with self.assertRaisesRegex(HistoryError, "NO_PROGRESS"):
                self.db.begin(self.task, self.head, "early", "unsubmitted")
            review = self.db.resume_feedback(*self.keys, approved=proposal["review_sha256"])
            self.assertEqual(self.db.resume_feedback(*self.keys, approved=proposal["review_sha256"]), review)
            self.assertIsNone(self.db.lineage_stop(self.task))
            self.assertEqual(self.db.status(last["run_id"]), last)
            self.assertEqual(self.db.contract(self.task), (self.head, self.frozen))
            self.assertEqual(self.db.time_budget(self.task)["used_seconds"], 40)

            fresh, prior = self.db.begin(self.task, self.head, "old", last["input_digest"])
            self.assertFalse(fresh)
            self.assertEqual(prior["run_id"], last["run_id"])
            fifth = self.run_case(5, 15, [.5, .5, .35, .25, .005])
            self.assertEqual((fifth["stop_reason"], fifth["remaining_revisions"]), ("NO_PROGRESS", 2))
            self.assertGreaterEqual(fifth["result"]["progress"]["stagnant_attempts"], 3)
            self.assertIsNone(self.db.active_feedback_review(self.task, self.head, last["run_id"]))
            self.assertEqual(self.db.lineage_stop(self.task), "NO_PROGRESS")
            with self.assertRaisesRegex(HistoryError, "FEEDBACK_RESUME_INELIGIBLE"):
                self.db.resume_feedback(*self.keys, approved=proposal["review_sha256"])
            with self.assertRaisesRegex(HistoryError, "FEEDBACK_REVIEW_ALREADY_SPENT"):
                self.db.resume_feedback(self.task, self.head, fifth["run_id"], fifth["input_digest"], self.keys[-1])

    def test_recovery_still_earns_continuation_under_the_original_policy(self):
        self.stop()
        with self.diagnostic():
            review = self.db.resume_feedback(*self.keys)
            self.db.resume_feedback(*self.keys, approved=review["review_sha256"])
        fifth = self.run_case(5, 15, [.39, .39, .34, .24, .005], new_feedback=True)
        self.assertIsNone(fifth["stop_reason"])
        self.assertEqual(fifth["result"]["progress"]["continuation_basis"], "regressed_page_restored")
        self.assertEqual(fifth["remaining_revisions"], 2)
        self.assertEqual(self.db.time_budget(self.task)["used_seconds"], 50)
        sixth = self.run_case(6, 15, [.28, .28, .32, .22, .005], new_feedback=True)
        seventh = self.run_case(7, 15, [.26, .26, .30, .20, .005], new_feedback=True)
        self.assertIsNone(sixth["stop_reason"])
        self.assertEqual((seventh["stop_reason"], seventh["remaining_revisions"]), ("REVISION_LIMIT", 0))
        with self.assertRaisesRegex(HistoryError, "REVISION_LIMIT"):
            self.db.begin(self.task, self.head, "exhausted", "snapshot-8")

    def test_unfunded_review_or_missing_measurement_does_not_resume(self):
        self.stop(max_seconds=40)
        with patch("gargli.guidance.design_repair_evidence", return_value={}):
            with self.assertRaisesRegex(HistoryError, "NEW_DESIGN_FEEDBACK_REQUIRED"):
                self.db.resume_feedback(*self.keys)
        with self.diagnostic(), self.assertRaisesRegex(HistoryError, "TIME_BUDGET"):
            self.db.resume_feedback(*self.keys)
        self.assertEqual(self.db.lineage_stop(self.task), "NO_PROGRESS")

    def test_measured_difference_on_an_unrelated_page_cannot_open_the_stopped_repair(self):
        last = self.stop()
        targets = last["result"]["progress"]["design_repair"]["items"]
        self.assertEqual(set(targets), {"design:invoice", "design:paper"})
        unrelated = {"regions": [{"item": "design:list", "densest_patches": [{"x": 10, "y": 20}]}]}
        with patch("gargli.guidance.design_repair_evidence", return_value=unrelated):
            with self.assertRaisesRegex(HistoryError, "NEW_DESIGN_FEEDBACK_REQUIRED"):
                self.db.resume_feedback(*self.keys)
        self.assertIsNone(self.db.active_feedback_review(self.task, self.head, last["run_id"]))
        self.assertEqual(self.db.lineage_stop(self.task), "NO_PROGRESS")

    def test_compare_and_swap_rechecks_request_spend_and_is_concurrent_safe(self):
        last = self.stop()
        with self.diagnostic():
            stale = self.db.resume_feedback(*self.keys)
            self.db.begin(self.task, self.head, "alias", last["input_digest"])
            with self.assertRaisesRegex(HistoryError, "FEEDBACK_REVIEW_DIGEST_MISMATCH"):
                self.db.resume_feedback(*self.keys, approved=stale["review_sha256"])
            current = self.db.resume_feedback(*self.keys)
            with ThreadPoolExecutor(2) as workers:
                futures = [workers.submit(History(self.path).resume_feedback, *self.keys,
                                          approved=current["review_sha256"]) for _ in range(2)]
                self.assertEqual(futures[0].result(), futures[1].result())
            _, underway = self.db.begin(self.task, self.head, "new", "new-target")
            self.assertEqual(underway["state"], "OUTCOME_UNKNOWN")
            with self.assertRaisesRegex(HistoryError, "OUTCOME_UNKNOWN"):
                self.db.begin(self.task, self.head, "racing", "other-target")
