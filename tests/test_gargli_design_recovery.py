"""One bounded chance to restore a known page after independently measured improvement."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from gargli.history import History
from gargli.progress import repair_policy


PAGES = {"invoice": "print.html", "paper": "print.html", "list": "list.html",
         "find": "search.html", "menu": "home.html"}


def rows(functional_passes, values):
    result = [{"id": f"f{n}", "checker": "functional", "code": "CASE_RESULT",
               "status": "PASS" if n < functional_passes else "FAIL"} for n in range(15)]
    for name, value in zip(PAGES, values, strict=True):
        result.append({"id": "design:" + name, "checker": "gargli-design", "code": "DESIGN_RESULT",
                       "status": "PASS" if value <= .01 else "FAIL",
                       "progress_metrics": {"changed_fraction": {"direction": "minimize", "min_delta": .001,
                                                                  "value": value}},
                       "visual_evidence": {"geometry_within_tolerance": True, "controls_match": True,
                                           "reference_sha256": name * 8}})
    result += [{"id": f"other{n}", "checker": "functional", "code": "CASE_RESULT", "status": "FAIL"}
               for n in range(26)]
    return result


class Experiment:
    def __init__(self, directory, *, scoped=True, patience=2, max_seconds=3600):
        self.db = History(Path(directory) / "qa.db")
        self.count = 0
        self.max_seconds = max_seconds
        contract = {"checklist": {"items": [{"id": r["id"]} for r in rows(0, [1] * 5)]},
                    "design_cases": [{"id": k, "reference": v} for k, v in PAGES.items()],
                    "repair_policy": repair_policy({"patience": patience}, scoped_design=scoped)}
        self.db.register("project", "contract", contract)

    def run(self, cases, *, issue=None, uncertain=False):
        self.count += 1
        _, run = self.db.begin("project", "contract", f"req{self.count}", f"source{self.count}",
                               seconds=10, calls=1, max_seconds=self.max_seconds)
        result = {"items": cases, "verdict": "STALE" if issue else "CHANGES_REQUIRED", "issue": issue}
        decision, _ = self.db.preview_progress(run["run_id"], result, uncertain)
        saved = self.db.finish(run["run_id"], result, failures=[("case", "checker", "FAIL")], uncertain=uncertain)
        return decision, saved["stop_reason"], saved["result"]["progress"]


class ScopedDesignRecoveryTests(unittest.TestCase):
    def experiment(self, **kwargs):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return Experiment(temp.name, **kwargs)

    def through_two(self, **kwargs):
        exp = self.experiment(**kwargs)
        first = exp.run(rows(7, [.3, .3, .5, .5, .5]))[0]
        second = exp.run(rows(15, [.4, .4, .6, .4, .3]))[0]
        self.assertEqual((first["passed"], second["passed"]), (7, 15))
        self.assertFalse(second["targeted_continuation"])
        return exp

    def third(self):
        return rows(15, [.5, .5, .35, .25, .005])

    def test_7_15_16_replay_preserves_score_and_incumbent(self):
        for scoped in (True, False):
            with self.subTest(scoped=scoped):
                exp = self.through_two(scoped=scoped)
                shown, stop, stored = exp.run(self.third())
                self.assertEqual((shown["state"], shown["passed"], shown["total"]), ("mixed", 16, 46))
                self.assertEqual(shown["best_attempt"], 1)
                self.assertEqual(shown, stored)
                self.assertEqual(stop, None if scoped else "NO_PROGRESS")
                if scoped:
                    self.assertEqual(shown["coverage_candidate"]["attempt"], 3)
                    self.assertEqual(shown["continuation_basis"], "repair_regressed_page")
                    target = shown["design_repair"]
                    self.assertEqual((target["page"], target["items"]), ("print.html", ["design:invoice", "design:paper"]))
                    flat, stopped, _ = exp.run(self.third())
                    self.assertEqual(stopped, "NO_PROGRESS")
                    self.assertFalse(flat["targeted_continuation"])

    def test_existing_seconds_cap_overrides_a_qualifying_opportunity(self):
        exp = self.through_two(max_seconds=30)
        planned, stop, stored = exp.run(self.third())
        self.assertTrue(planned["targeted_continuation"])
        self.assertFalse(stored["targeted_continuation"])
        self.assertEqual(stop, "TIME_BUDGET")

    def test_missing_evidence_new_damage_or_lost_pass_cannot_earn_a_credit(self):
        for variant in ("lost_pass", "missing", "checker", "second_page", "geometry", "control", "ref_changed",
                        "stale", "uncertain"):
            with self.subTest(variant=variant):
                exp = self.through_two()
                data = self.third()
                by_id = {i["id"]: i for i in data}
                if variant == "lost_pass":
                    by_id["f8"]["status"] = "FAIL"
                elif variant == "missing":
                    by_id["design:paper"]["visual_evidence"].pop("controls_match")
                elif variant == "checker":
                    by_id["design:paper"]["checker"] = "unrelated"
                elif variant == "second_page":
                    by_id["design:list"]["progress_metrics"]["changed_fraction"]["value"] = .9
                elif variant in ("geometry", "control"):
                    axis = "geometry_within_tolerance" if variant == "geometry" else "controls_match"
                    by_id["design:list"]["visual_evidence"][axis] = False
                elif variant == "ref_changed":
                    by_id["design:paper"]["visual_evidence"]["reference_sha256"] = "different"
                planned, stop, _ = exp.run(data, issue="TARGET_CHANGED" if variant == "stale" else None,
                                           uncertain=variant == "uncertain")
                self.assertFalse(planned["targeted_continuation"])
                self.assertIsNotNone(stop)

    def test_restored_axes_and_oscillating_same_page(self):
        exp = self.through_two()
        cases = self.third()
        exp.run(cases)
        repaired = rows(15, [.4, .4, .35, .25, .005])
        restored, stop, _ = exp.run(repaired)
        self.assertIsNone(stop)
        self.assertNotIn("design_repair", restored)
        self.assertEqual(restored["continuation_basis"], "regressed_page_restored")
        another = rows(15, [.5, .5, .1, .14, .005])
        again, _, _ = exp.run(another)
        self.assertFalse(again["targeted_continuation"])
        self.assertEqual(again["design_recovery_state"]["credited_pages"], ["print.html"])

    def test_same_pass_set_needs_material_all_time_gains_on_independent_pages(self):
        for next_values, expected in (([.4, .4, .2991, .25, .5], False), ([.4, .4, .299, .25, .5], True)):
            with self.subTest(values=next_values):
                exp = self.experiment(patience=1)
                exp.run(rows(15, [.3, .3, .3, .3, .5]))
                decision, reason, _ = exp.run(rows(15, next_values))
                self.assertEqual(decision["targeted_continuation"], expected)
                self.assertEqual(reason, None if expected else "NO_PROGRESS")

    def test_past_protected_pass_and_global_page_limit(self):
        exp = self.through_two(patience=3)
        exp.run(self.third())
        exp.run(rows(15, [.4, .4, .35, .25, .005]))
        second, _, _ = exp.run(rows(15, [.2, .2, .45, .05, .005]))
        self.assertEqual(second["design_recovery_state"]["credited_pages"], ["print.html", "list.html"])
        exp.run(rows(15, [.2, .2, .35, .05, .005]))
        third, _, _ = exp.run(rows(15, [.05, .05, .04, .25, .005]))
        self.assertFalse(third["targeted_continuation"])
        self.assertEqual(len(third["design_recovery_state"]["credited_pages"]), 2)
