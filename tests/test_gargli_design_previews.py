"""A batch must be scored before the model's two comparison images are chosen."""
import base64
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from gargli import design_previews, mcp
from test_gargli_guidance import screen


class DesignPreviewTests(unittest.TestCase):
    def batch(self, directory, pages):
        cases, rows = [], []
        for n, page in enumerate(pages):
            key = f"case-{n}"
            case = {"id": key, "reference": page}
            cases.append(case)
            evidence = screen([(n % 8, (n // 8) % 6)])
            row = {"id": f"design:{key}", "case": key, "checker": "gargli-design", "status": "FAIL",
                   "visual_evidence": evidence, "progress_metrics": {"changed_fraction": 1 / 48}}
            design_previews.stage(directory, n, row)
            rows.append(row)
        packets = design_previews.collect(directory, cases, {row["case"]: row for row in rows})
        return cases, rows, packets

    def test_late_regression_and_targeted_repair_reach_mcp_as_different_scored_pages(self):
        with tempfile.TemporaryDirectory() as temp:
            cases, rows, packets = self.batch(Path(temp), ["home"] * 22 + ["list"] * 5 + ["detail"] * 4)
        original_facts = [(r["status"], r["progress_metrics"], r["visual_evidence"]["current_sha256"]) for r in rows]
        regression = [r["id"] for r in rows[-9:]]
        compare = {"regressed_items": regression, "design_repair": {"items": regression[-2:]}}
        prior = copy.deepcopy(rows)
        for old in prior[:2]:
            old["visual_evidence"]["previews"] = {}
        design_previews.retain(rows, cases, packets, compare, {"result": {"items": prior, "verdict": "CHANGES_REQUIRED"}}, 2)
        selected = [r for r in rows if "previews" in r["visual_evidence"]]
        self.assertEqual(len(selected), 2)
        self.assertEqual({cases[rows.index(r)]["reference"] for r in selected}, {"list", "detail"})
        self.assertTrue(all(r["id"] in regression for r in selected))
        result = {"items": rows, "progress": compare}
        response, images = mcp._model_result({"result": result, "repair_guidance": {
            "focus_items": [{"item": r["id"]} for r in rows]}})
        self.assertEqual(next(iter(response["repair_guidance"])), "attached_previews")
        links = response["repair_guidance"]["attached_previews"]
        self.assertIn(links[0]["item"], compare["design_repair"]["items"])
        self.assertEqual(len(images), 6)
        self.assertLessEqual(sum(len(i["data"]) for i in images), 128 * 1024)
        self.assertNotIn('"body":', json.dumps(response))
        stale = {"result": result, "current_issue": "TARGET_CHANGED",
                 "repair_guidance": {"focus_items": [{"item": r["id"]} for r in selected]}}
        self.assertEqual(mcp._model_result(stale)[1], [])

        for link, block in zip(links, images):
            scored = next(r for r in selected if r["id"] == link["item"])
            self.assertEqual(scored["visual_evidence"]["previews"][link["role"]]["body"], block["data"])
            self.assertEqual(link["sha256"], hashlib.sha256(base64.b64decode(block["data"])).hexdigest())
        self.assertEqual(original_facts, [(r["status"], r["progress_metrics"], r["visual_evidence"]["current_sha256"])
                                          for r in rows])

    def test_candidate_mismatch_and_symlink_are_reported_without_invalidating_score(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            cases, rows, _ = self.batch(directory, ["a", "b", "c"])
            (directory / "preview-0").write_text("other")
            (directory / "preview-1").unlink()
            (directory / "preview-1").symlink_to(directory / "preview-2")
            packets = design_previews.collect(directory, cases, {row["case"]: row for row in rows})
            self.assertEqual(list(packets), [rows[-1]["case"]])
            self.assertEqual([row["visual_evidence"].get("preview_issue") for row in rows],
                             ["PREVIEW_UNAVAILABLE", "PREVIEW_UNAVAILABLE", None])
            self.assertTrue(all(row["status"] == "FAIL" for row in rows))

    def test_unique_page_fallback_and_turn_rotation(self):
        with tempfile.TemporaryDirectory() as temp:
            cases, first, packets = self.batch(Path(temp), ["a", "a", "b", "c", "d", "e"])
        second = copy.deepcopy(first)
        design_previews.retain(first, cases, packets, {}, None, 1)
        design_previews.retain(second, cases, packets, {}, {"result": {"items": first, "verdict": "CHANGES_REQUIRED"}}, 2)
        def pages(rows):
            return [case["reference"] for case, row in zip(cases, rows) if "previews" in row["visual_evidence"]]
        self.assertEqual(pages(first), ["a", "b"])
        self.assertEqual(pages(second), ["c", "d"])
        with tempfile.TemporaryDirectory() as temp:
            cases, rows, packets = self.batch(Path(temp), ["a", "a"])
        design_previews.retain(rows, cases, packets, {}, None, 1)
        self.assertEqual(pages(rows), ["a", "a"])
