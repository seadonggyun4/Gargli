"""Visual repair locations report independent findings from a settled, required region."""
import base64
import copy
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from gargli import guidance, mcp, png, repair_crops


def observation():
    size = {"width": 180, "height": 160}
    before = [bytes(540) for _ in range(160)]
    after = list(before)
    for y in range(90, 130):
        after[y] = bytes(300) + b"\xff" * 60 + bytes(180)
    raw = [png._encoded(p, 180, 160, 2) for p in (before, after)]
    ref, cur = [png.parse(data, size) for data in raw]
    v = png.ComparisonBudget().compare(cur, ref, with_previews=True)
    ctrl = {"match": False, "mismatch_count": 1, "reference_count": 2, "current_count": 3,
            "examples": [{"position": 3, "difference": "sequence_length", "reference": None, "current": {
                "role": "link", "bounds": {"x": 6, "y": 4, "width": 20, "height": 8}}}]}
    v.update(coordinate_space="retained region CSS pixels", threshold={"metric": "changed_fraction",
             "observed": .04, "maximum": .01}, control_comparison=ctrl, repair_axes={
                 "controls": ctrl, "geometry": {"tolerance_px": 1}, "pixels": {"reference_size": size, "current_size": size}})
    row = {"id": "page", "case": "scoped", "basis": "f.html · main", "checker": "gargli-design",
           "status": "FAIL", "code": "DESIGN_MISMATCH", "visual_evidence": v}
    return row, raw


def report(row):
    return {"items": [row], "snapshot": "a" * 64, "design_scope": {"required_items": [row["id"]]}, "verdict": "CHANGES_REQUIRED",
            "progress": {"regressed_items": [row["id"]]}}


class RepairDiagnosticTests(unittest.TestCase):
    def test_pixel_samples_are_distinct_from_semantic_examples(self):
        row, _ = observation()
        old = report(copy.deepcopy(row))
        old["items"][0]["visual_evidence"]["reference_sha256"] = "f" * 64
        d = guidance.design_repair_evidence(report(row), old)["regions"][0]
        self.assertEqual(d["sample_extent_y_px"], [90, 130])
        self.assertFalse(d["sampled_control_boxes_overlap_any_reported_patch"])
        self.assertEqual(d["control_sequence"]["current_count"], 3)
        self.assertFalse(d["previous_observation"]["same_reference_capture"])
        row["visual_evidence"]["control_comparison"]["examples"][0]["current"]["bounds"].update(x=101, y=95)
        self.assertTrue(guidance.design_repair_evidence(report(row))["regions"][0][
            "sampled_control_boxes_overlap_any_reported_patch"])

    def test_only_settled_required_first_party_failures_supply_diagnostics(self):
        row, _ = observation()
        for key, value in (("status", "PASS"), ("code", "OTHER"), ("checker", "custom")):
            with self.subTest(key):
                self.assertFalse(guidance.design_repair_evidence(report({**row, key: value})))
        self.assertFalse(guidance.design_repair_evidence({**report(row), "issue": "TARGET_CHANGED"}))
        self.assertFalse(guidance.design_repair_evidence({**report(row), "design_scope": {}}))

    def test_pair_positional_rows_and_widgets_without_aliasing_different_tags(self):
        old = {"controls": {"link": 1}, "tables": [{"top": 2, "height": 70, "rows": 2, "samples": [
            {"row": 1, "top": 2, "height": 35, "widgets": [{"tag": "input", "margin_block_start": 2}]},
            {"row": 2, "top": 37, "height": 35, "widgets": [{"tag": "button", "top": 1}]}]}]}
        new = copy.deepcopy(old)
        new["controls"].update(link=1, radio=3)
        new["tables"][0]["samples"][0]["widgets"][0]["margin_block_start"] = 4
        new["tables"][0]["samples"][1].update(top=38, widgets=[{"tag": "a", "top": 2}])
        facts = guidance.replayed_layout({"reference": old, "current": new})
        self.assertEqual(facts["visible_role_count_differences"], [{"role": "radio", "reference": 0, "current": 3}])
        rows = facts["table_comparisons"][0]["rows"]
        self.assertEqual(rows[0]["sampled_widgets"][0]["reference_current_px"]["margin_block_start"], [2, 4])
        self.assertNotIn("sampled_widgets", rows[1])
        self.assertEqual(rows[1]["reference_current_top_px"], [37, 38])

    def test_crop_preserves_native_pixels_and_rejects_unrelated_bytes(self):
        row, (ref, cur) = observation()
        result = repair_crops.native_detail(ref, cur, row)
        context, previews = result
        self.assertEqual(context["crop"]["width"], 128)
        self.assertEqual(context["current_sha256"], hashlib.sha256(cur).hexdigest())
        self.assertEqual(set(previews), {"reference", "current", "diff"})
        for image in previews.values():
            png.parse(base64.b64decode(image["body"]), {k: image[k] for k in ("width", "height")})
        self.assertNotEqual(previews["reference"]["sha256"], previews["current"]["sha256"])
        self.assertIsNone(repair_crops.native_detail(cur, ref, row))
        forged = copy.deepcopy(row)
        forged["visual_evidence"]["repair_axes"]["pixels"]["reference_size"]["width"] = 16000
        self.assertIsNone(repair_crops.native_detail(ref, cur, forged))

    def test_control_only_detail_uses_observed_control_even_without_pixel_patches(self):
        row, (ref, cur) = observation()
        row["visual_evidence"]["patches"] = []
        detail, _ = repair_crops.native_detail(ref, cur, row, axis="controls")
        self.assertEqual(detail["focus"], "control_example")
        self.assertEqual((detail["crop"]["x"], detail["crop"]["y"]), (0, 0))
        self.assertIsNone(repair_crops.native_detail(cur, ref, row, axis="controls"))
        row["visual_evidence"]["repair_axes"]["controls"]["examples"][0]["current"]["bounds"] = {}
        self.assertIsNone(repair_crops.native_detail(ref, cur, row, axis="controls"))

    def test_primary_controls_are_first_on_wire_and_displace_old_crop_target(self):
        row, _ = observation()
        older = {**copy.deepcopy(row), "id": "older", "case": "other"}
        result = report(older)
        result["items"].append(row)
        result["progress"]["design_repair"] = {"items": ["older"]}
        priority = {"item": "page", "axis": "controls", "related_items": []}
        guide = {"focus_items": [{"item": "older"}, {"item": "page"}], "repair_priority": priority}
        value, images = mcp._model_result({"result": result, "next_action": "revise", "repair_guidance": guide})
        self.assertEqual(next(iter(value)), "repair_guidance")
        self.assertEqual(next(iter(value["repair_guidance"])), "repair_priority")
        self.assertEqual(len(images), 3)
        self.assertEqual({label["item"] for label in value["repair_guidance"]["attached_previews"]}, {"page"})

    def test_snapshot_wire_has_diagnostic_and_six_images_without_full_history(self):
        row, (ref, cur) = observation()
        result = report(row)
        diagnostic = guidance.design_repair_evidence(result)
        payload = {"contract": "old", "snapshot": "source", "feedback_resume": {"next_action": "revise"},
                   "repair_guidance": {"action": "revise", "focus_items": [{"item": "page"}],
                                       "design_diagnostic": diagnostic}}
        record = {"geometry": {side: {"controls": {}, "tables": []} for side in ("reference", "current")}, "native_detail": repair_crops.native_detail(ref, cur, row)}
        with patch("gargli.repair_observation.read_observation", return_value=record) as reader:
            value, images = mcp._model_result(payload, Path("."), resumed_result=result)
            reader.assert_called_once_with(Path("."), row, snapshot=result["snapshot"])
            self.assertEqual(len(images), 6)
            links = value["repair_guidance"]["attached_previews"]
            self.assertEqual([r["scope"] for r in links], ["native_resolution_crop"] * 3 + ["region_overview"] * 3)
            self.assertEqual(links[0]["item"], "page")
            self.assertEqual(next(iter(value)), "repair_guidance")
            self.assertNotIn("result", value)
            self.assertNotIn('"body"', json.dumps(value))
            self.assertNotIn("native_detail", json.dumps(value))
            self.assertEqual(mcp._model_result({**payload, "issue": "TARGET_CHANGED"}, Path("."),
                                               resumed_result=result)[1], [])
            reader.reset_mock()
            legacy = {k: value for k, value in result.items() if k != "snapshot"}
            _, overviews = mcp._model_result(payload, Path("."), resumed_result=legacy)
            reader.assert_not_called()
            self.assertEqual(len(overviews), 3)
        self.assertEqual(result["items"][0]["status"], "FAIL")
