"""A verified failing axis drives the next repair without changing the grader."""
import copy
import unittest

from gargli.guidance import describe
from gargli.repair_priority import select


def region(item, *, page="review", extra=0, role="button", pixels=False, geometry=False):
    controls = {"reference_count": 5, "current_count": 5 + extra, "mismatch_count": abs(extra),
                "name_additions": {"count": 2}, "examples": []}
    if extra:
        witness = {"position": 3, "difference": "sequence_length", "reference": None, "current": {"role": role}}
        controls.update(examples=[witness], first_differing_position=witness)
    return {"id": item, "case": item, "basis": page + " · main", "checker": "gargli-design",
            "status": "FAIL" if extra or pixels or geometry else "PASS", "code": "DESIGN_MISMATCH",
            "visual_evidence": {"reference_page": page, "reference_sha256": "a" * 64, "current_sha256": "b" * 64,
                                "controls_match": extra == 0, "geometry_within_tolerance": not geometry,
                                "threshold": {"metric": "changed_fraction", "maximum": .01,
                                              "observed": .03 if pixels else .003},
                                "repair_axes": {"pixels": {"within_tolerance": not pixels}, "controls": controls,
                                                "geometry": {"current_minus_reference_px": {"height": 5} if geometry else {}}}}}


def result(*rows):
    return {"verdict": "CHANGES_REQUIRED", "items": list(rows),
            "design_scope": {"required_items": [r["id"] for r in rows if r.get("checker") == "gargli-design"]}}


class PriorityTests(unittest.TestCase):
    def test_satisfied_axes_in_old_repair_do_not_outrank_current_control_only_blocker(self):
        passing = {"id": "bulk-action", "status": "PASS", "code": "OK"}
        now = result(region("dialog", pixels=True), region("desktop", extra=4), region("phone", extra=4),
                     region("state", extra=4, pixels=True), region("unrelated", page="other", extra=4),
                     region("different-control", extra=4, role="link"), passing)
        now["progress"] = {"design_repair": {"axes": {"desktop": ["pixels"], "dialog": ["geometry"]}}}
        old = copy.deepcopy(now)
        before = copy.deepcopy(now)
        p = select(now, previous_result=old)
        self.assertEqual((p["item"], p["axis"], p["single_axis_cases"]), ("desktop", "controls", 2))
        self.assertEqual(p["related_items"], ["phone", "state"])
        self.assertEqual(p["satisfied_axes"], ["geometry", "pixels"])
        self.assertEqual(p["previous_comparable_axis"], "still_failing")
        self.assertEqual(p["evidence"]["current_count"], 9)
        self.assertEqual(p["evidence"]["permitted_name_additions"], 2)
        self.assertIn("keyboard", p["action"])
        self.assertEqual(now, before)
        self.assertEqual(p["next_independent_blocker"]["item"], "dialog")

    def test_previous_primary_may_have_two_blockers_but_the_alternate_is_a_different_case(self):
        data = result(region("one", extra=3, pixels=True))
        self.assertNotIn("next_independent_blocker", select(data))
        data = result(region("one", extra=3, pixels=True), region("two", pixels=True))
        p = select(data, lost=["one"])
        self.assertEqual((p["item"], p["next_independent_blocker"]["item"]), ("one", "two"))

    def test_replay_two_submissions_after_pixel_recovery_with_controls_unchanged(self):
        # Minimized native receipts: four regions had passing pixels/geometry, one
        # still failed pixels; all five had the same measured +28 controls.
        def scene(item, count, fraction):
            row = region(item, extra=28, role="radio", pixels=fraction > .01)
            v = row["visual_evidence"]
            v["repair_axes"]["controls"].update(reference_count=count, current_count=count + 28)
            v["threshold"]["observed"] = fraction
            return row
        observed = [scene("d", 25, .0033118084664476416), scene("m", 25, .005042969024197026),
                    scene("m2", 25, .005042969024197026), scene("container", 34, .0030450837742504407),
                    scene("container2", 38, .049870480599647264)]
        previous = result(*observed)
        for fraction in (.02050248291459757, .017033777471852106):
            overlay = region("overlay", pixels=True)
            overlay["visual_evidence"]["threshold"]["observed"] = fraction
            data = result(overlay, *observed)
            data["progress"] = {"design_repair": {"axes": {"d": ["pixels"]}}, "regressed_items": []}
            plan = select(data, previous_result=previous)
            self.assertEqual((plan["item"], plan["axis"], plan["single_axis_cases"], plan["observed_group_size"]),
                             ("d", "controls", 4, 5))
            self.assertEqual(plan["previous_comparable_axis"], "still_failing")
            self.assertEqual((plan["evidence"]["reference_count"], plan["evidence"]["current_count"]), (25, 53))
            previous = data

    def test_reselect_after_repair_and_keep_measurements_separate(self):
        rows = [region("wide", extra=4), region("narrow", extra=4), region("overlay", pixels=True)]
        self.assertEqual(select(result(*rows))["item"], "wide")
        self.assertEqual(select(result(region("wide"), region("narrow"), rows[-1]))["axis"], "pixels")
        previous = result(region("moved", extra=2))
        current = result(region("moved", extra=2))
        current["items"][0]["visual_evidence"]["reference_sha256"] = "c" * 64
        self.assertNotIn("previous_comparable_axis", select(current, previous_result=previous))

    def test_lost_behavior_and_active_axis_regression_precede_measured_group(self):
        behavior = {"id": "save", "status": "FAIL", "code": "CASE_FAILED", "checker": "api", "observed": "409"}
        data = result(region("wide", extra=3), region("phone", extra=3), region("overlay", pixels=True), behavior)
        data["progress"] = {"regressed_items": ["overlay"], "design_repair": {"axes": {"overlay": ["pixels"]}}}
        self.assertEqual(select(data)["item"], "overlay")
        p = select(data, lost=["save"])
        self.assertEqual((p["item"], p["axis"], p["evidence"]["observed"]), ("save", "behavior", "409"))
        self.assertEqual(select(result(behavior))["item"], "save")
        # A stale recovery axis carries no priority even if an earlier comparison regressed.
        data["progress"]["design_repair"]["axes"]["overlay"] = ["controls"]
        self.assertEqual(select(data)["item"], "wide")

    def test_unsettled_or_incomplete_observations_never_become_product_targets(self):
        row = region("wide", extra=4)
        self.assertIsNone(select(dict(result(row), issue="STALE")))
        self.assertIsNone(select(dict(result(row), verdict="UNVERIFIED")))
        self.assertIsNone(select(result(dict(row, status="UNVERIFIED"))))
        self.assertIsNone(select(dict(result(row), design_scope={"required_items": []})))
        del row["visual_evidence"]["geometry_within_tolerance"]
        self.assertIsNone(select(result(row)))
        self.assertIsNone(select(result(region("wide"))))

    def test_native_guidance_keeps_passes_and_terminal_state_takes_precedence(self):
        current = {"state": "FINISHED", "current_verdict": "CHANGES_REQUIRED", "next_action": "revise",
                   "run_id": "r2", "input_digest": "d", "attempt": 2, "remaining_revisions": 2,
                   "result": result(region("small", pixels=True), region("w", extra=3),
                                    region("n", extra=3), region("keep"))}
        p = describe(current, None)
        self.assertEqual(p["protect_items"], ["keep"])
        self.assertEqual(p["focus_items"][0]["item"], p["repair_priority"]["item"])
        self.assertNotIn("repair_priority", describe(dict(current, next_action="stop", stop_reason="NO_PROGRESS"), None))
