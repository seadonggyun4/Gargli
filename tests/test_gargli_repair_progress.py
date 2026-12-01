"""Fixed-criterion progress decisions exercised through durable reservation and completion."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from gargli.history import History, HistoryError
from gargli.progress import repair_policy


def item(key, state, metrics=None, *, code=None, observed="checker output", checker="suite"):
    row = {"id": key, "checker": checker, "status": state, "code": code or "CASE_" + state, "observed": observed}
    if metrics is not None:
        row["progress_metrics"] = metrics
    return row


def measure(value, direction="minimize", delta=0.5):
    return {"value": value, "direction": direction, "min_delta": delta}


class RepairPolicyTests(unittest.TestCase):
    def test_normalize_and_bound_operator_limits(self):
        self.assertEqual(repair_policy(), {"version": 2, "max_revisions": 12, "patience": 2})
        self.assertEqual(repair_policy({"max_revisions": 0, "patience": 1})["max_revisions"], 0)
        for bad in (1, [], {"new": True}, {"max_revisions": False}, {"max_revisions": -1},
                    {"max_revisions": 65}, {"patience": 0}, {"patience": 1.5}, {"patience": 17}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                repair_policy(bad)


class DurableProgressTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "qa.db"
        self.history = History(self.db)
        self.request = 0

    def register(self, ids=("view", "flow"), policy=None, digest="contract1", previous=None, *, version=2):
        self.digest = digest
        contract = {"checklist": {"items": [{"id": i} for i in ids]},
                    "repair_policy": repair_policy(policy, version=version)}
        self.history.register("task", self.digest, contract, previous=previous, reason="reviewed suite")

    def submit(self, rows, *, verdict=None, snapshot=None, uncertain=False, issue=None, **budget):
        self.request += 1
        ids = {"request_id": f"request-{self.request}", "input_digest": snapshot or f"snapshot-{self.request}"}
        dispatch, run = self.history.begin("task", self.digest, **ids, **budget)
        if not dispatch:
            return run
        if verdict is None:
            verdict = "PASSED" if all(r["status"] == "PASS" for r in rows) else "CHANGES_REQUIRED"
        failures = [(r["id"], "checker-1", r["code"]) for r in rows if r["status"] != "PASS"]
        return self.history.finish(run["run_id"], {"verdict": verdict, "items": rows, "issue": issue},
                                   failures=failures, uncertain=uncertain)

    def test_more_passes_then_smaller_visual_error_then_all_pass(self):
        ids = [str(i) for i in range(15)]
        self.register(ids)
        def outcome(passed, error):
            return [item(i, "PASS" if int(i) < passed else "FAIL",
                         {"pixel_error": measure(error)} if i == "14" and passed < 15 else None) for i in ids]
        first = self.submit(outcome(7, 5.75))
        second = self.submit(outcome(11, 5.75))
        third = self.submit(outcome(11, 2.89))
        last = self.submit(outcome(15, 0))
        self.assertEqual([r["stop_reason"] for r in (first, second, third, last)], [None]*4)
        comparisons = [r["result"]["progress"] for r in (first, second, third, last)]
        self.assertEqual([v["state"] for v in comparisons], ["baseline", "improved", "improved", "complete"])
        self.assertEqual(comparisons[2]["improved_items"], ["14"])
        self.assertEqual(third["result"]["verdict"], "CHANGES_REQUIRED")
        for run in (first, second, third, last):
            self.assertEqual(run["result"]["progress"]["best_snapshot"], run["input_digest"])
            self.assertEqual(self.history.status(run["run_id"]), run)
        self.assertEqual(History(self.db, readonly=True).latest("task", self.digest), last)

    def test_regression_and_conflicting_metrics_keep_the_incumbent_across_restart(self):
        self.register(policy={"patience": 3})
        def pair(states, lo, hi):
            return [item("view", states[0], {"error": measure(lo), "coverage": measure(hi, "maximize")}),
                    item("flow", states[1])]
        first = self.submit(pair(["FAIL", "PASS"], 10, 2))
        tradeoff = self.submit(pair(["FAIL", "PASS"], 8, 1))
        self.assertEqual(tradeoff["result"]["progress"]["state"], "mixed")
        self.assertEqual(tradeoff["result"]["progress"]["regressed_items"], ["view"])
        self.history = History(self.db)
        tradeoff = self.submit(pair(["PASS", "FAIL"], 1, 9))
        decision = tradeoff["result"]["progress"]
        self.assertEqual((decision["improved_items"], decision["regressed_items"]), (["view"], ["flow"]))
        self.assertEqual((decision["best_run_id"], decision["stagnant_attempts"]), (first["run_id"], 2))
        restored = self.submit(pair(["FAIL", "PASS"], 9.5, 2.5))
        self.assertEqual(restored["result"]["progress"]["state"], "improved")
        self.assertEqual(restored["result"]["progress"]["best_attempt"], 4)
        self.assertEqual(restored["result"]["progress"]["stagnant_attempts"], 0)

    def test_small_changes_accumulate_against_best_and_noise_does_not_reset_patience(self):
        self.register(("view",))
        def row(n, text):
            return [item("view", "FAIL", {"loss": measure(n, delta=0.1)}, observed=text)]
        one = self.submit(row(0.3, 'initial'))
        near = self.submit(row(0.25, 'arbitrary prose'))
        improved = self.submit(row(0.2, 'different screenshot hash'))
        steady = self.submit(row(0.2, 'improved by 90%'))
        last = self.submit(row(0.16, 'runner finished faster'))
        self.assertEqual(near["result"]["progress"]["best_run_id"], one["run_id"])
        self.assertEqual(near["result"]["progress"]["state"], "flat")
        self.assertEqual(improved["result"]["progress"]["state"], "improved")
        self.assertEqual(steady["result"]["progress"]["stagnant_attempts"], 1)
        self.assertEqual(last["result"]["progress"]["best_run_id"], improved["run_id"])
        self.assertEqual(last["stop_reason"], "NO_PROGRESS")
        with self.assertRaisesRegex(HistoryError, "NO_PROGRESS"):
            self.submit(row(0.04, 'unused new target'))
        self.assertEqual(self.history.latest('task', self.digest), last)

    def test_missing_metrics_cannot_promote_a_candidate_that_gains_a_passing_case(self):
        self.register(policy={"patience": 1})
        prior = self.submit([item("view", "FAIL", {"error": measure(10)}), item("flow", "FAIL")])
        current = self.submit([item("view", "FAIL"), item("flow", "PASS")])
        decision = current["result"]["progress"]
        self.assertEqual((decision["state"], decision["regressed_items"]), ("mixed", ["view"]))
        self.assertEqual(decision["best_run_id"], prior["run_id"])
        self.assertEqual(decision["coverage_candidate"]["run_id"], prior["run_id"])
        self.assertEqual(current["stop_reason"], "NO_PROGRESS")

    def test_only_new_pass_coverage_earns_a_targeted_continuation(self):
        self.register(("A", "B", "C", "view"), {"patience": 1})
        def rows(passed, error):
            return [item(k, "PASS" if k in passed else "FAIL") for k in ("A", "B", "C")] + [
                item("view", "FAIL", {"error": measure(error)})]
        first = self.submit(rows("A", 10))
        rescued = self.submit(rows("AB", 12))
        progress = rescued["result"]["progress"]
        self.assertEqual((progress["state"], progress["stagnant_attempts"], rescued["stop_reason"]),
                         ("mixed", 1, None))
        self.assertTrue(progress["targeted_continuation"])
        self.assertEqual(progress["best_run_id"], first["run_id"])
        expected = {"snapshot": rescued["input_digest"], "run_id": rescued["run_id"],
                    "attempt": 2, "passed_items": ["A", "B"]}
        self.assertEqual(progress["coverage_candidate"], expected)
        self.history = History(self.db)
        # The comparable best can improve independently while B starts failing again.
        strict = self.submit(rows("A", 8))
        self.assertEqual(strict["result"]["progress"]["best_run_id"], strict["run_id"])
        self.assertEqual(strict["result"]["progress"]["coverage_candidate"], expected)
        for passed in ("AB", "AC"):
            # A reviewed successor gets its own comparison; test each path against the original.
            if passed == "AC":
                self.register(("A", "B", "C", "view"), {"patience": 1}, "successor", self.digest)
                self.submit(rows("A", 10))
                rescued = self.submit(rows("AB", 12))
                strict = self.submit(rows("A", 8))
            exhausted = self.submit(rows(passed, 12))
            decision = exhausted["result"]["progress"]
            self.assertEqual(exhausted["stop_reason"], "NO_PROGRESS")
            self.assertFalse(decision["targeted_continuation"])
            self.assertEqual(decision["coverage_candidate"]["run_id"], rescued["run_id"])
            self.assertEqual(decision["best_run_id"], strict["run_id"])

    def test_v1_frozen_policy_keeps_its_original_stop_and_progress_shape(self):
        self.register(policy={"patience": 1}, version=1)
        first = self.submit([item("view", "FAIL", {"error": measure(1)}), item("flow", "FAIL")])
        last = self.submit([item("view", "FAIL", {"error": measure(2)}), item("flow", "PASS")])
        decision = last["result"]["progress"]
        self.assertEqual((last["stop_reason"], decision["state"], decision["best_run_id"]),
                         ("NO_PROGRESS", "mixed", first["run_id"]))
        self.assertNotIn("coverage_candidate", decision)
        self.assertNotIn("targeted_continuation", decision)

    def test_coverage_gain_respects_all_lineage_budgets(self):
        for cap, stop in [({"max_revisions": 1}, "REVISION_LIMIT"), ({"max_calls": 2}, "CALL_BUDGET"),
                          ({"max_seconds": 2}, "TIME_BUDGET"), ({"max_requests": 2}, "REQUEST_BUDGET")]:
            with self.subTest(stop=stop), TemporaryDirectory() as td:
                self.history = History(Path(td) / "db")
                self.register(policy={"patience": 1})
                self.submit([item("view", "FAIL", {"error": measure(1)}), item("flow", "FAIL")], **cap)
                last = self.submit([item("view", "FAIL", {"error": measure(2)}), item("flow", "PASS")])
                self.assertEqual(last["stop_reason"], stop)
                self.assertFalse(last["result"]["progress"]["targeted_continuation"])
                self.assertEqual(last["result"]["progress"]["coverage_candidate"]["run_id"], last["run_id"])

    def test_incomplete_case_evidence_cannot_earn_extra_attempt(self):
        for state in ("CHECKER_EXIT", "INVALID_METRICS", "CASE_SKIPPED"):
            with self.subTest(state=state), TemporaryDirectory() as td:
                self.history = History(Path(td) / "db")
                self.register(("view", "flow", "third"), {"patience": 1})
                first = self.submit([item("view", "FAIL", {"error": measure(1)}),
                                     item("flow", "FAIL"), item("third", "FAIL")])
                third = item("third", "UNVERIFIED", code=state)
                if state == "INVALID_METRICS":
                    third = dict(item("third", "FAIL"), progress_metrics_issue=state)
                last = self.submit([item("view", "FAIL", {"error": measure(2)}), item("flow", "PASS"), third])
                self.assertIsNotNone(last["stop_reason"])
                self.assertFalse(last["result"]["progress"]["targeted_continuation"])
                self.assertEqual(last["result"]["progress"]["coverage_candidate"]["run_id"], first["run_id"])

    def test_human_missing_stale_or_unsettled_result_does_not_replace_verified_best(self):
        for verdict, state, issue, unknown, reason in [
                ("CHANGES_REQUIRED", "UNVERIFIED", None, False, "MISSING_EVIDENCE"),
                ("BLOCKED", "NEEDS_JUDGMENT", None, False, "HUMAN_REVIEW_REQUIRED"),
                ("STALE", "PASS", None, False, "STALE"),
                ("BLOCKED", "PASS", "CHECKPOINT_UNAVAILABLE", False, "CHECKPOINT_UNAVAILABLE"),
                ("UNVERIFIED", "PASS", None, True, "OUTCOME_UNKNOWN")]:
            with self.subTest(reason=reason), TemporaryDirectory() as td:
                self.history = History(Path(td) / "db")
                self.register()
                first = self.submit([item("flow", "FAIL"), item("view", "FAIL")])
                last = self.submit([item("flow", "FAIL"), item("view", state)], verdict=verdict,
                                   uncertain=unknown, issue=issue)
                self.assertEqual(last["stop_reason"], reason)
                self.assertEqual(last["result"]["progress"]["best_run_id"], first["run_id"])
                self.assertEqual(self.history.lineage_stop("task"), reason)

    def test_ancillary_nonzero_exit_never_passes_or_hides_an_actionable_failure(self):
        self.register()
        first = self.submit([item("flow", "FAIL"), item("view", "UNVERIFIED", code="CHECKER_EXIT")])
        self.assertIsNone(first["stop_reason"])
        second = self.submit([item("flow", "PASS"), item("view", "UNVERIFIED", code="CHECKER_EXIT")],
                             verdict="UNVERIFIED")
        self.assertEqual(second["stop_reason"], "MISSING_EVIDENCE")
        self.assertEqual(second["result"]["progress"]["best_run_id"], first["run_id"])

    def test_unrelated_checker_exit_stops_even_when_another_checker_reports_failure(self):
        self.register()
        result = self.submit([item("flow", "FAIL", checker="login"),
                              item("view", "UNVERIFIED", checker="screenshots", code="CHECKER_EXIT")])
        self.assertEqual(result["stop_reason"], "MISSING_EVIDENCE")
        self.assertIsNone(result["result"]["progress"]["best_run_id"])

    def test_reviewed_successor_resets_comparison_but_not_consumed_budget(self):
        self.register(("A",), {"patience": 1, "max_revisions": 2})
        self.submit([item("A", "FAIL")])
        stopped = self.submit([item("A", "FAIL")])
        self.assertEqual(stopped["stop_reason"], "NO_PROGRESS")
        self.register(("B",), {"patience": 5, "max_revisions": 50}, "contract2", previous="contract1")
        self.assertIsNone(self.history.lineage_stop("task"))
        self.assertIsNone(self.history.latest("task", "contract2"))
        current = self.submit([item("B", "FAIL")])
        self.assertEqual(current["remaining_revisions"], 0)
        self.assertEqual(current["stop_reason"], "REVISION_LIMIT")
        self.assertEqual(current["result"]["progress"]["best_run_id"], current["run_id"])
        self.assertEqual(current["result"]["progress"]["state"], "baseline")
        self.assertEqual(self.history.latest("task", "contract1"), stopped)

    def test_review_before_first_submission_cannot_raise_original_revision_ceiling(self):
        self.register(("A",), {"max_revisions": 0})
        self.register(("B",), {"max_revisions": 12}, "contract2", previous="contract1")
        only = self.submit([item("B", "FAIL")])
        self.assertEqual(only["stop_reason"], "REVISION_LIMIT")
        self.assertEqual(only["remaining_revisions"], 0)

    def test_unknown_policy_versions_and_incomplete_contracts_cannot_dispatch(self):
        for policy in ({"version": 3}, {"version": True}, {"version": 1}, {"version": 2},
                       {**repair_policy(), "extra": 1}):
            with self.subTest(policy=policy), self.assertRaises(HistoryError):
                self.history.register("task", "contract1", {"repair_policy": policy})

    def test_reviewed_upgrade_can_continue_legacy_failure_with_legacy_budget(self):
        self.history.register("task", "legacy", {"scope": "API"})
        for i in range(2):
            _, run = self.history.begin("task", "legacy", f"req{i}", f"snapshot{i}")
            old = self.history.finish(run["run_id"], {"legacy_output": "failed"}, failures=[("A", "1", "FAIL")])
        self.assertEqual(old["stop_reason"], "REPEATED_FAILURE")
        self.history.register("task", "still-legacy", {"scope": "API2"}, previous="legacy", reason="review")
        self.assertEqual(self.history.lineage_stop("task"), "REPEATED_FAILURE")
        self.register(("A",), {"max_revisions": 15}, previous="still-legacy")
        self.assertIsNone(self.history.lineage_stop("task"))
        new = self.submit([item("A", "FAIL")])
        self.assertEqual(new["result"]["progress"]["state"], "baseline")
        self.assertEqual((new["attempt"], new["remaining_revisions"]), (3, 1))
        self.assertEqual(self.history.status(old["run_id"]), old)

    def test_unknown_run_blocks_reviewed_successor(self):
        self.register()
        _, pending = self.history.begin("task", self.digest, "lost", "target")
        self.register(digest="contract2", previous="contract1")
        self.assertEqual(self.history.lineage_stop("task"), "OUTCOME_UNKNOWN")
        self.assertEqual(self.history.latest("task", "contract1"), pending)
        with self.assertRaisesRegex(HistoryError, "OUTCOME_UNKNOWN"):
            self.history.begin("task", "contract2", "new-id", "new-target")

    def test_same_snapshot_alias_has_one_dispatch_and_does_not_spend_progress_patience(self):
        self.register()
        first = self.submit([item("view", "FAIL"), item("flow", "PASS")], snapshot="unchanged")
        gate = Barrier(3)
        def alias(i):
            gate.wait()
            return History(self.db).begin("task", self.digest, f"alias-{i}", "unchanged")
        with ThreadPoolExecutor(max_workers=3) as pool:
            replies = list(pool.map(alias, range(3)))
        for dispatch, reply in replies:
            self.assertFalse(dispatch)
            self.assertEqual(reply, first)
        next_run = self.submit([item("view", "FAIL"), item("flow", "PASS")])
        self.assertEqual(next_run["result"]["progress"]["stagnant_attempts"], 1)

    def test_interrupted_submission_can_find_its_last_completed_incumbent_without_redispatch(self):
        self.register()
        original = self.submit([item("view", "FAIL"), item("flow", "FAIL")])
        improved = self.submit([item("view", "PASS"), item("flow", "FAIL")])
        self.submit([item("view", "FAIL"), item("flow", "FAIL")])
        _, pending = self.history.begin("task", self.digest, "interrupted", "unfinished")
        ro = History(self.db, readonly=True)
        self.assertIsNone(ro.status(pending["run_id"])["result"])
        self.assertEqual(ro.best_before("task", self.digest, pending["attempt"]), improved)
        self.assertEqual(ro.best_before("task", self.digest, original["attempt"]), original)
        self.assertIsNone(ro.best_before("task", "other-contract", pending["attempt"]))
        self.assertEqual(ro.lineage_stop("task"), "OUTCOME_UNKNOWN")

    def test_preview_captures_only_incumbents_and_finish_rechecks_current_head(self):
        self.register()
        observations = [
            ([item("view", "FAIL"), item("flow", "FAIL")], True),
            ([item("view", "PASS"), item("flow", "FAIL")], True),
            ([item("view", "PASS"), item("flow", "FAIL")], False),
            ([item("view", "PASS"), item("flow", "PASS")], True)]
        for index, (rows, capture) in enumerate(observations):
            _, run = self.history.begin("task", self.digest, str(index), f"snapshot-{index}")
            result = {"items": rows, "verdict": "CHANGES_REQUIRED" if index < 3 else "PASSED"}
            self.assertEqual(self.history.preview_best(run["run_id"], result), capture)
            self.assertFalse(self.history.preview_best(run["run_id"], result, True))
            if index == 3:
                self.register(digest="contract2", previous="contract1")
                self.assertFalse(self.history.preview_best(run["run_id"], result))
            done = self.history.finish(run["run_id"], result, failures=[])
            best = done["result"]["progress"]["best_run_id"]
            self.assertEqual(best == run["run_id"], capture and index != 3)
        self.assertEqual(done["result"]["verdict"], "STALE")
        self.assertEqual(done["stop_reason"], "STALE")

    def test_request_limit_consumed_by_alias_stops_a_repair_but_can_report_current_pass(self):
        for status, reason in [("FAIL", "REQUEST_BUDGET"), ("PASS", None)]:
            with self.subTest(status=status), TemporaryDirectory() as td:
                self.history = History(Path(td) / "db")
                self.register(("A",))
                run = self.submit([item("A", status)], max_requests=2, snapshot="same")
                self.assertIsNone(run["stop_reason"])
                self.assertFalse(self.history.begin("task", self.digest, "alias", "same")[0])
                self.assertEqual(self.history.lineage_stop("task"), reason)
                with self.assertRaisesRegex(HistoryError, "REQUEST_BUDGET"):
                    self.history.begin("task", self.digest, "further", "another")
                self.register(("A",), digest="reviewed", previous=self.digest)
                self.assertEqual(self.history.lineage_stop("task"), "REQUEST_BUDGET")

    def test_uncertain_reservation_has_priority_over_exhausted_request_limit(self):
        self.register()
        self.history.begin("task", self.digest, "only", "unfinished", max_requests=1)
        self.assertEqual(self.history.lineage_stop("task"), "OUTCOME_UNKNOWN")
        with self.assertRaisesRegex(HistoryError, "OUTCOME_UNKNOWN"):
            self.history.begin("task", self.digest, "new", "another")

    def test_next_full_checker_reservation_must_be_affordable(self):
        self.register(("A",))
        current = self.submit([item("A", "FAIL")], calls=6, max_calls=10)
        self.assertEqual(current["stop_reason"], "CALL_BUDGET")
        self.assertEqual(current["result"]["progress"]["best_run_id"], current["run_id"])


if __name__ == "__main__":
    unittest.main()
