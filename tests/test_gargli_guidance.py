"""Exercise the guidance seen by the agent, including MCP image block provenance."""
import base64
import copy
import hashlib
import json
import unittest
from unittest.mock import Mock

from gargli import guidance, png
from gargli.mcp import Connection, _model_result
from gargli.mcp_tools import TOOLS


def screen(points):
    size = {"width": 8, "height": 6}
    blank = [bytes(24)] * 6
    rows = [bytearray(row) for row in blank]
    for x, y in points:
        rows[y][x * 3] = 255
    def decode(pixels):
        return png.parse(png._encoded(pixels, 8, 6, 2), size)
    return png.ComparisonBudget().compare(decode(rows), decode(blank), with_previews=True)


def run(attempt, evidence):
    rows = [{"id": "toolbar", "status": "FAIL", "code": "VISUAL", "visual_evidence": evidence},
            {"id": "checkout", "status": "PASS", "code": "OK"}]
    result = {"items": rows, "progress": {"regressed_items": ["toolbar"]}}
    return {"run_id": f"r{attempt}", "attempt": attempt, "input_digest": str(attempt) * 64,
            "state": "FINISHED", "current_verdict": "CHANGES_REQUIRED",
            "next_action": "revise", "remaining_revisions": 2, "result": result}


class AgentGuidanceTests(unittest.TestCase):
    def test_first_regression_reports_comparison_and_protected_cases_without_a_user_message(self):
        old = run(1, screen([(2, 3)]))
        new = run(2, screen([(2, 3), (1, 1)]))
        guide = guidance.describe(new, old)
        self.assertEqual(guide["compared_to"]["run_id"], "r1")
        self.assertEqual(guide["protect_items"], ["checkout"])
        location = guide["focus_items"][0]["location"]
        self.assertEqual(location["bbox"], {"x": 1, "y": 1, "width": 2, "height": 3})
        change = location["thumbnail_change_since_comparison"]
        self.assertEqual(change["units"], "thumbnail_pixels")
        self.assertEqual(change["bbox"], {"x": 1, "y": 1, "width": 1, "height": 1})
        self.assertEqual(change["resolution"], {"width": 8, "height": 6})
        wire, images = _model_result({**new, "repair_guidance": guide})
        self.assertEqual([p["role"] for p in wire["repair_guidance"]["attached_previews"]],
                         ["reference", "current", "diff"])
        for preview in wire["repair_guidance"]["attached_previews"]:
            block = images[preview["content_index"] - 1]
            self.assertEqual(block["mimeType"], "image/png")
            self.assertEqual(hashlib.sha256(base64.b64decode(block["data"])).hexdigest(), preview["sha256"])
        self.assertNotIn('"body":', json.dumps(wire))
        self.assertIn("body", new["result"]["items"][0]["visual_evidence"]["previews"]["current"])

    def test_extreme_finite_metric_deltas_survive_mcp_serialization(self):
        for first, second, expected in [(-1e308, 1e308, "2E+308"), (1e308, -1e308, "-2E+308"), (4, 2, -2)]:
            with self.subTest(first=first):
                old, new = run(1, None), run(2, None)
                for record, value in ((old, first), (new, second)):
                    row = record["result"]["items"][0]
                    del row["visual_evidence"]
                    row["progress_metrics"] = {"balance": {"value": value, "direction": "minimize", "min_delta": 1}}
                tools = Mock(tools=TOOLS, in_app_only=False)
                tools.call.return_value = {**new, "repair_guidance": guidance.describe(new, old)}
                conn = Connection(tools)
                conn.phase = "ready"
                reply = conn.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                     "params": {"name": "gargli_status", "arguments": {"run_id": "r2"}}})
                result = reply["result"]
                self.assertFalse(result["isError"])
                decoded = json.loads(result["content"][0]["text"])
                self.assertEqual(result["structuredContent"], decoded)
                measure = decoded["repair_guidance"]["focus_items"][0]["metric_deltas"]["balance"]
                self.assertEqual((measure["reference"], measure["current"]), (first, second))
                if isinstance(expected, str):
                    self.assertIsNone(measure["change"])
                    self.assertEqual(measure["change_decimal"], expected)
                else:
                    self.assertEqual(measure["change"], expected)
                    self.assertNotIn("change_decimal", measure)

    def test_alias_can_receive_visual_without_duplicating_blocks(self):
        current = run(1, screen([(1, 2)]))
        copied = dict(current["result"]["items"][0], id="toolbar-alias")
        copied["visual_evidence"] = {"preview_item_id": "toolbar"}
        current["result"]["items"].append(copied)
        value = {**current, "repair_guidance": {"focus_items": [{"item": "toolbar-alias"}, {"item": "toolbar"}]}}
        wire, images = _model_result(value)
        self.assertEqual(len(images), 3)
        self.assertEqual({p["item"] for p in wire["repair_guidance"]["attached_previews"]}, {"toolbar-alias"})

    def test_one_visual_for_256_checklist_aliases_preserves_each_item_and_receipt(self):
        current = run(1, screen([(1, 2)]))
        common = current["result"]["items"][0]
        common.update(checker="ui", case="banner", observed="32 pixels differ", evidence="stdout:sha256:" + "a"*64)
        for with_previews in (True, False):
            with self.subTest(with_previews=with_previews):
                visual = common["visual_evidence"].copy()
                if not with_previews:
                    visual.pop("previews")
                rows = []
                for i in range(256):
                    item_visual = visual.copy()
                    if i and with_previews:
                        item_visual.pop("previews")
                        item_visual["preview_item_id"] = "item-0"
                    rows.append({**common, "id": f"item-{i}", "visual_evidence": item_visual})
                current["result"]["items"] = rows
                guide = guidance.describe(current, None)
                # Focus priority is independent of the stored owner order.
                guide["focus_items"].reverse()
                wire, images = _model_result({**current, "repair_guidance": guide})
                rendered = wire["result"]["items"]
                self.assertEqual(len(rendered), 256)
                for i, row in enumerate(rendered):
                    for field in ("id", "status", "code", "observed", "evidence"):
                        self.assertEqual(row[field], rows[i][field])
                self.assertEqual(sum("bbox" in r["visual_evidence"] for r in rendered), 1)
                self.assertTrue(all(r["visual_evidence"]["visual_item_id"] == "item-0" for r in rendered[1:]))
                focused = wire["repair_guidance"]["focus_items"]
                self.assertEqual([d["item"] for d in focused], [r["id"] for r in reversed(rows)])
                self.assertEqual(sum("location" in d for d in focused), 1)
                self.assertTrue(all(d["location_item_id"] == "item-255" for d in focused[1:]))
                self.assertEqual(len(images), 3 if with_previews else 0)
                if with_previews:
                    self.assertEqual({p["item"] for p in wire["repair_guidance"]["attached_previews"]}, {"item-255"})

    def test_distinct_cases_keep_original_wire_shape_even_with_identical_pixels(self):
        current = run(1, screen([(2, 3)]))
        first = current["result"]["items"][0]
        first.update(case="first", checker="ui")
        current["result"]["items"] = [first, dict(copy.deepcopy(first), id="second-item", case="second")]
        guide = guidance.describe(current, None)
        value = {**current, "repair_guidance": guide}
        expected = copy.deepcopy(value)
        blocks = []
        mapping = []
        for row in expected["result"]["items"]:
            previews = row["visual_evidence"]["previews"]
            for role in ("reference", "current", "diff"):
                record = previews[role]
                blocks.append({"type": "image", "mimeType": "image/png", "data": record.pop("body")})
                mapping.append({"item": row["id"], "role": role, "content_index": len(blocks),
                                "sha256": record["sha256"]})
        expected["repair_guidance"]["attached_previews"] = mapping
        wire, images = _model_result(value)
        self.assertEqual(json.dumps(wire, separators=(",", ":")), json.dumps(expected, separators=(",", ":")))
        self.assertEqual(images, blocks)

    def test_terminal_state_has_no_repair_instruction_or_images(self):
        current = run(2, screen([(1, 2)]))
        for decision in ("UNVERIFIED", "STALE", "BLOCKED", "CHANGES_REQUIRED"):
            with self.subTest(decision=decision):
                current.update(current_verdict=decision, next_action="stop", stop_reason="NO_PROGRESS")
                guide = guidance.describe(current, None)
                self.assertEqual(guide["action"], "stop")
                self.assertEqual(guide["remaining_items"], ["toolbar"])
                self.assertNotIn("focus_items", guide)
                self.assertNotIn("Recheck", guide["instruction"])
                self.assertEqual(guide["protect_items"], ["checkout"] if decision == "CHANGES_REQUIRED" else [])
                self.assertEqual(_model_result({**current, "repair_guidance": guide})[1], [])


if __name__ == "__main__":
    unittest.main()
