"""Repair feedback across multiple retained reference regions."""
import copy
import unittest

from gargli.guidance import describe
from gargli.mcp import _model_result


def observation(item, basis, **overrides):
    return {
        "id": item, "case": item, "status": "FAIL", "code": "DESIGN_MISMATCH", "checker": "gargli-design",
        "basis": basis, "visual_evidence": {
            "reference_sha256": "a" * 64, "current_sha256": "b" * 64,
            "style_differences": [{
                "landmark": "table", "property": "font-size", "reference": "13px", "current": "12.5px",
            }],
        }, **overrides,
    }


def submission(rows, required):
    return {"run_id": "example", "attempt": 1, "input_digest": "1" * 64, "state": "FINISHED",
            "next_action": "revise", "current_verdict": "CHANGES_REQUIRED", "remaining_revisions": 3,
            "result": {"items": rows, "design_scope": {"required_items": required}}}


class SharedDesignGuidanceTests(unittest.TestCase):
    def test_repeated_observation_reaches_model_once_per_distinct_basis_without_changing_the_result(self):
        rows = [observation("list", "list.html · main"), observation("list-mobile", "list.html · main"),
                observation("search", "search.html · main"), observation("cms", "login.html · body"),
                observation("missing", "missing.html · main", status="UNVERIFIED"),
                observation("external", "other.html · main", checker="custom"),
                observation("preserve", "ok.html · main", status="PASS", code="DESIGN_MATCH")]
        record = submission(rows, [r["id"] for r in rows if r["id"] != "cms"])
        before = copy.deepcopy(record)
        wire, _ = _model_result({**record, "repair_guidance": describe(record, None)})
        guide = wire["repair_guidance"]
        summary, = guide["shared_style_differences"]
        self.assertEqual((summary["landmark"], summary["property"], summary["reference"], summary["current"]),
                         ("table", "font-size", "13px", "12.5px"))
        self.assertEqual(summary["distinct_reference_pages"], 2)
        self.assertEqual(summary["distinct_reference_regions"], 2)
        self.assertEqual(summary["examples"], [{"item": "list", "basis": "list.html · main"},
                                              {"item": "search", "basis": "search.html · main"}])
        self.assertEqual(guide["focus_items"][0]["design_basis"], "list.html · main")
        self.assertEqual(guide["protect_items"], ["preserve"])
        self.assertEqual(record, before)

    def test_different_values_and_duplicate_states_are_not_shared_css_evidence(self):
        rows = [observation("one", "a.html · main"), observation("mobile", "a.html · main"),
                observation("body", "a.html · body"),
                observation("two", "b.html · main")]
        rows[-1]["visual_evidence"]["style_differences"][0]["current"] = "14px"
        self.assertNotIn("shared_style_differences", describe(submission(rows, [r["id"] for r in rows]), None))

    def test_regression_target_and_observed_axes_reach_the_first_model_focus(self):
        first = observation("first", "first.html · body")
        target = observation("target", "second.html · main")
        axes = {"pixels": {"within_tolerance": True},
                "geometry": {"current_minus_reference_px": {"height": 4}},
                "controls": {"first_differing_position": {"position": 2}}}
        target["visual_evidence"]["repair_axes"] = axes
        run = submission([first, target], ["first", "target"])
        repair = {"items": ["target"], "page": "second.html"}
        run["result"]["progress"] = {"design_repair": repair}
        result, _ = _model_result({**run, "repair_guidance": describe(run, None)})
        guide = result["repair_guidance"]
        self.assertEqual(guide["design_repair"], repair)
        self.assertEqual(guide["focus_items"][0]["item"], "target")
        self.assertEqual(guide["focus_items"][0]["location"]["repair_axes"], axes)

    def test_stale_submission_only_guides_resubmission(self):
        record = submission([observation("one", "a.html · main")], ["one"])
        record.update(next_action="resubmit_stable_snapshot", current_issue="STALE", current_verdict="UNVERIFIED")
        guide = describe(record, None)
        self.assertEqual(guide["protect_items"], [])
        self.assertIn("fresh request ID", guide["instruction"])
        self.assertNotIn("shared_style_differences", guide)
        self.assertNotIn("focus_items", guide)
