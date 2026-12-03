from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from gargli import design_stability, png


def image(*values):
    row = bytes(component for value in values for component in (value, 0, 0, 255))
    return png.parse(png._encoded([row], len(values), 1, 6), {"width": len(values), "height": 1})


def frame(*values, surface_evidence=None):
    return SimpleNamespace(position_space="document", pixels=image(*values), box={"x": 2}, controls=["button"], content_origin={"x": 0},
                           scroll_extent={"width": len(values)}, masked=False, action_effects=[],
                           surface_evidence=surface_evidence)


def mismatch(changed, maximum=0):
    return {"status": "FAIL", "code": "DESIGN_MISMATCH", "observed": "Initial difference measured",
            "evidence": "initial-render-digests",
            "visual_evidence": {"geometry_within_tolerance": True, "controls_match": True,
                                "unmatched_extent_pixels": 0, "changed_pixels": changed,
                                "threshold": {"maximum": maximum}},
            "progress_metrics": {"changed_fraction": {"value": changed}}}


class DesignStabilityTests(unittest.TestCase):
    def test_stable_one_pixel_css_color_change_fails_on_same_threshold(self):
        ref = frame(0, 0, 0); actual = frame(0, 7, 0)
        original = mismatch(1)
        result = design_stability.classify(original, ref, actual, lambda: ref, lambda: actual)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["visual_evidence"]["render_stability"]["stable_changed_pixels"], 1)
        self.assertNotIn("render_stability", original["visual_evidence"])

    def test_only_reference_changed_during_repeat_is_unverified(self):
        ref = frame(0, 1, 0); actual = frame(0, 0, 0)
        result = design_stability.classify(mismatch(1), ref, actual, lambda: actual, lambda: actual)
        self.assertEqual((result["status"], result["code"]), ("UNVERIFIED", "DESIGN_RENDER_UNSTABLE"))
        self.assertNotIn("progress_metrics", result)
        self.assertEqual(result["visual_evidence"]["render_stability"]["reference_variation_pixels"], 1)

    def test_target_variation_does_not_grant_pass(self):
        ref = frame(0, 0); actual = frame(0, 1)
        result = design_stability.classify(mismatch(1), ref, actual, lambda: ref, lambda: ref)
        self.assertEqual(result["status"], "UNVERIFIED")
        self.assertEqual(result["visual_evidence"]["render_stability"]["target_variation_pixels"], 1)

    def test_changed_declared_action_effect_blocks_marginal_pixel_comparison(self):
        ref, target, repeated = frame(0, 0), frame(5, 0), frame(5, 0)
        target.action_effects = [{"effect": True}]
        repeated.action_effects = [{"effect": False}]
        result = design_stability.classify(mismatch(1), ref, target, lambda: ref, lambda: repeated)
        self.assertEqual((result["status"], result["code"]), ("UNVERIFIED", "DESIGN_RENDER_UNSTABLE"))

    def test_same_numbers_from_a_different_position_space_cannot_certify_repeat(self):
        ref, target, repeated = frame(0, 0), frame(5, 0), frame(5, 0)
        repeated.position_space = "viewport"
        result = design_stability.classify(mismatch(1), ref, target, lambda: ref, lambda: repeated)
        self.assertEqual((result["status"], result["code"]), ("UNVERIFIED", "DESIGN_RENDER_UNSTABLE"))

    def test_unknown_position_does_not_confirm_marginal_pixel_noise(self):
        ref, target = frame(0, 0), frame(5, 0)
        result = mismatch(1)
        result["visual_evidence"]["geometry_within_tolerance"] = None
        final = design_stability.classify(result, ref, target, lambda: frame(5, 0), lambda: target)
        self.assertEqual((final["status"], final["code"]), ("UNVERIFIED", "DESIGN_RENDER_UNSTABLE"))

    def test_noise_elsewhere_does_not_hide_reproduced_product_change(self):
        ref, actual = frame(0, 0, 0), frame(0, 7, 0)
        result = design_stability.classify(mismatch(1), ref, actual, lambda: frame(8, 0, 0), lambda: actual)
        measured = result["visual_evidence"]["render_stability"]
        self.assertEqual((result["status"], measured["stable_changed_pixels"], measured["reference_variation_pixels"]),
                         ("FAIL", 1, 1))

    def test_margin_above_nonzero_threshold_requires_enough_reproducible_pixels(self):
        ref, actual = frame(*([0]*10)), frame(5, 5, *([0]*8))
        original = mismatch(2, 0.1)
        result = design_stability.classify(original, ref, actual, lambda: frame(5, *([0]*9)), lambda: actual)
        self.assertEqual((result["status"], result["visual_evidence"]["render_stability"]["stable_changed_pixels"]),
                         ("UNVERIFIED", 1))
        self.assertEqual(result["visual_evidence"]["threshold"], {"maximum": 0.1})

    def test_repeat_measurement_error_and_changed_geometry_block(self):
        ref, actual = frame(0, 0), frame(0, 1)
        for callback in (Mock(side_effect=ValueError("fixture unavailable")), lambda: frame(0, 0, 0)):
            with self.subTest(callback=callback):
                r = design_stability.classify(mismatch(1), ref, actual, callback, lambda: actual)
                self.assertEqual(r["code"], "DESIGN_RENDER_UNSTABLE")

    def test_nonpixel_and_large_or_already_passed_results_are_not_retried(self):
        ref, actual = frame(0, 0, 0), frame(0, 1, 1)
        should_not_run = Mock(side_effect=AssertionError("unscheduled repeat"))
        samples = [mismatch(2), {"code": "DESIGN_MATCH"}, {"code": "DESIGN_TARGET_MISSING"}]
        for field, value in (("unmatched_extent_pixels", 1), ("geometry_within_tolerance", False),
                             ("controls_match", False)):
            row = mismatch(1); row["visual_evidence"][field] = value
            samples.append(row)
        for original in samples:
            with self.subTest(original=original):
                self.assertIs(design_stability.classify(original, ref, actual, should_not_run, should_not_run),
                              original)
        should_not_run.assert_not_called()
