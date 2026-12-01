"""Measured repair progress beyond a previously incurred tradeoff."""
import unittest

from gargli.progress import assess, repair_policy


def metric(value, *, direction="minimize"):
    return {"value": value, "direction": direction, "min_delta": 0.1}


def rows(desktop, sms, mobile, *, feature=False, protected=True, quality=None):
    desktop_metrics = {"error": metric(desktop)}
    if quality is not None:
        desktop_metrics["quality"] = metric(quality, direction="maximize")
    return [
        {"id": "desktop", "status": "FAIL", "progress_metrics": desktop_metrics},
        {"id": "sms", "status": "FAIL", "progress_metrics": {"error": metric(sms)}},
        {"id": "mobile", "status": "FAIL", "progress_metrics": {"error": metric(mobile)}},
        {"id": "feature", "status": "PASS" if feature else "FAIL"},
        {"id": "protected", "status": "PASS" if protected else "FAIL"},
    ]


class Replay:
    def __init__(self, version=3, patience=2):
        self.runs = {}
        self.previous = self.best = None
        self.policy = repair_policy({"patience": patience}, version=version)

    def submit(self, items, *, issue=None, uncertain=False, snapshot=None):
        number = len(self.runs) + 1
        run = {"run_id": str(number), "input_digest": snapshot or str(number), "attempt": number}
        result = {"items": [dict(i, checker="suite", code=i.get("code", "CASE_RESULT")) for i in items],
                  "verdict": "CHANGES_REQUIRED", "issue": issue}
        decision, stop = assess(self.policy, {r["id"] for r in items}, run, result,
                                previous=self.previous, best=self.best, uncertain=uncertain)
        run["result"] = dict(result, progress=decision)
        self.runs[run["run_id"]] = self.previous = run
        self.best = self.runs.get(decision["best_run_id"])
        return decision, stop


def through_coverage_gain(version=3):
    replay = Replay(version=version)
    replay.submit(rows(1.292, 3.743, 1.538))
    _, regressed = replay.submit(rows(1.292, 3.743, 1.639))
    gained, reason = replay.submit(rows(1.292, 1.495, 1.639, feature=True))
    return replay, gained, (regressed, reason)


class MixedProgressTests(unittest.TestCase):
    def test_recorded_4_to_7_mixed_gain_does_not_change_the_strict_best(self):
        for version, streak, stop in ((2, 3, "NO_PROGRESS"), (3, 0, None)):
            with self.subTest(version=version):
                replay, gained, stops = through_coverage_gain(version)
                self.assertEqual(stops, (None, None))
                latest, reason = replay.submit(rows(1.022, 1.049, 1.639, feature=True))
                self.assertEqual((reason, latest["state"], latest["stagnant_attempts"]), (stop, "mixed", streak))
                self.assertEqual(latest["regressed_items"], ["mobile"])
                self.assertEqual(latest["best_run_id"], "1")
                self.assertEqual(latest["coverage_candidate"]["run_id"], "3")
                if version == 3:
                    self.assertEqual((gained["continuation_basis"], latest["continuation_basis"]),
                                     ("coverage_gain", "metric_gain"))
                    self.assertEqual(latest["metric_frontier"]["run_id"], "4")
                    self.assertTrue(latest["targeted_continuation"])
                else:
                    self.assertNotIn("metric_frontier", latest)
                    self.assertNotIn("continuation_basis", latest)

    def test_gain_does_not_hide_a_fresh_metric_loss_or_lost_pass(self):
        for changed in (rows(1.022, 1.2, 1.739, feature=True),
                        rows(1.022, 1.2, 1.639, feature=True, protected=False)):
            with self.subTest(changed=changed):
                replay, gained, _ = through_coverage_gain()
                latest, _ = replay.submit(changed)
                self.assertIsNone(latest["continuation_basis"])
                self.assertEqual(latest["stagnant_attempts"], 1)
                self.assertEqual(latest["metric_frontier"], gained["metric_frontier"])
                self.assertEqual(latest["coverage_candidate"], gained["coverage_candidate"])

    def test_a_new_pass_with_a_simultaneous_regression_does_not_buy_a_retry(self):
        replay = Replay(patience=1)
        first, _ = replay.submit(rows(2, 2, 1.5))
        last, stop = replay.submit(rows(2, 2, 1.7, feature=True))
        self.assertEqual(stop, "NO_PROGRESS")
        self.assertIsNone(last["continuation_basis"])
        self.assertEqual(last["coverage_candidate"], first["coverage_candidate"])

    def test_improving_an_old_score_without_new_high_water_does_not_buy_oscillations(self):
        replay, _, _ = through_coverage_gain()
        frontier, _ = replay.submit(rows(1.022, 1.049, 1.639, feature=True))
        worse, _ = replay.submit(rows(1.222, 1.249, 1.639, feature=True))
        returned, stop = replay.submit(rows(1.022, 1.049, 1.639, feature=True))
        self.assertIsNone(worse["continuation_basis"])
        self.assertIsNone(returned["continuation_basis"])
        self.assertEqual(returned["metric_frontier"], frontier["metric_frontier"])
        self.assertEqual(stop, "NO_PROGRESS")

    def test_subthreshold_drift_cannot_walk_back_previously_improved_metrics(self):
        replay, _, _ = through_coverage_gain()
        base, _ = replay.submit(rows(1.022, 1.049, 1.639, feature=True))
        # Gains in sms coexist with tiny successive losses in desktop.
        later, _ = replay.submit(rows(1.082, .94, 1.639, feature=True))
        self.assertEqual(later["continuation_basis"], "metric_gain")
        self.assertEqual(later["metric_frontier"]["metrics"]["desktop"],
                         base["metric_frontier"]["metrics"]["desktop"])
        drifted, _ = replay.submit(rows(1.142, .82, 1.639, feature=True))
        self.assertIsNone(drifted["continuation_basis"])

    def test_require_comparable_same_axis_improvement_since_previous_and_frontier(self):
        replay = Replay()
        replay.submit(rows(2, 3, 1.5, quality=10))
        replay.submit(rows(2, 3, 1.7, quality=10))
        replay.submit(rows(2, 3, 1.7, quality=10, feature=True))
        near, _ = replay.submit(rows(1.95, 3, 1.7, quality=10.08, feature=True))
        self.assertIsNone(near["continuation_basis"])
        # The quality gain since the frontier is material; the gain since the
        # previous attempt is not, and desktop has not crossed either boundary.
        last, stop = replay.submit(rows(1.94, 3, 1.7, quality=10.11, feature=True))
        self.assertIsNone(last["continuation_basis"])
        self.assertEqual(stop, "NO_PROGRESS")
        higher = Replay()
        higher.submit(rows(2, 3, 1.5, quality=10))
        higher.submit(rows(2, 3, 1.7, quality=10))
        higher.submit(rows(2, 3, 1.7, quality=10, feature=True))
        latest, _ = higher.submit(rows(2, 3, 1.7, quality=10.1, feature=True))
        self.assertEqual(latest["continuation_basis"], "metric_gain")

    def test_widely_separated_exponents_do_not_round_up_to_a_material_gain(self):
        for version, states in ((2, ["baseline", "improved"]), (3, ["baseline", "flat"])):
            with self.subTest(version=version):
                replay = Replay(version)
                for value, state in zip((1e30, 1), states):
                    items = rows(value, 2, 2)
                    items[0]["progress_metrics"]["error"]["min_delta"] = 1e30
                    result, _ = replay.submit(items)
                    self.assertEqual(result["state"], state)
                if version == 3:
                    self.assertIsNone(result["continuation_basis"])
                    exact = rows(0, 2, 2)
                    exact[0]["progress_metrics"]["error"]["min_delta"] = 1e30
                    fresh = Replay()
                    first = rows(1e30, 2, 2)
                    first[0]["progress_metrics"]["error"]["min_delta"] = 1e30
                    fresh.submit(first)
                    self.assertEqual(fresh.submit(exact)[0]["continuation_basis"], "metric_gain")

    def test_missing_measurement_unverified_or_same_target_cannot_receive_continuation(self):
        for kind in ("missing", "unverified", "dupe", "uncertain"):
            with self.subTest(kind=kind):
                replay, prior, _ = through_coverage_gain()
                current = rows(1.022, 1.049, 1.639, feature=True)
                if kind == "missing":
                    current[2].pop("progress_metrics")
                elif kind == "unverified":
                    current[2].update(status="UNVERIFIED", code="CHECKER_EXIT")
                latest, stop = replay.submit(current, uncertain=kind == "uncertain",
                                             snapshot="3" if kind == "dupe" else "4")
                self.assertFalse(latest["targeted_continuation"])
                self.assertEqual(latest["metric_frontier"], prior["metric_frontier"])
                if kind == "uncertain":
                    self.assertEqual(stop, "OUTCOME_UNKNOWN")
