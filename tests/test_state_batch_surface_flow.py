"""End-to-end coverage for an independently frozen workflow page split over two calls."""
from hashlib import sha256
import importlib.util
import json
import unittest

import test_gargli_state_service as state_service


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install Gargli's design extra")
class BatchedSurfaceFlow(unittest.TestCase):
    def test_passing_dialog_and_function_cannot_hide_an_outside_pixel_difference(self):
        fixture = state_service.RequiredStateService()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        opened = b"""<!doctype html><meta charset="utf-8">
<style>body{margin:0}aside{width:30px;height:30px;background:#0055bb}</style>
<aside></aside><dialog open><button>Save</button></dialog>"""
        frozen = fixture.root / "reference/opened.html"
        target = fixture.root / "product/opened.html"
        frozen.write_bytes(opened)
        target.write_bytes(opened.replace(b"#0055bb", b"#cc2200"))
        base, dialog = fixture.manifest["cases"]
        dialog.update(reference="reference/opened.html", target="product/opened.html",
                      reference_selector="dialog", target_selector="dialog")
        del dialog["actions"]
        fixture.manifest["surface_ownership"] = [{
            "parent": "screen", "state": "details", "reference": dialog["reference"],
            "reference_sha256": sha256(opened).hexdigest(), "target": dialog["target"],
            "viewport": base["viewport"], "reference_selector": "body",
            "target_selector": "body", "actions": [],
        }]
        fixture.manifest["state_batches"] = [
            {"id":"closed-view", "cases":["initial"], "timeout_seconds":60},
            {"id":"opened-view", "cases":["details"], "timeout_seconds":90},
        ]
        (fixture.root / "reference/manifest.json").write_text(json.dumps(fixture.manifest))
        registered = fixture.register("complete")
        preflight = fixture.session.call("gargli_status", {"preflight":True})
        self.assertEqual(preflight["budget"]["seconds"]["required"], 270)
        self.assertEqual(preflight["budget"]["calls"]["required"], 3)

        first, parent = fixture.submit(registered, "batched-mismatch")
        results = {state["case"]:state for state in parent["state_results"]}
        self.assertEqual(len(results), 3)
        self.assertEqual((results["initial"]["status"], results["details"]["status"]), ("PASS", "PASS"))
        surface, = set(results) - {"initial", "details"}
        self.assertEqual(results[surface]["status"], "FAIL")
        self.assertGreater(results[surface]["changed_pixels"], 0)
        self.assertEqual((parent["status"], first["current_verdict"]), ("FAIL", "CHANGES_REQUIRED"))
        target.write_bytes(opened)
        fixed, parent = fixture.submit(registered, "batched-repaired")
        self.assertEqual((parent["status"], fixed["current_verdict"]), ("PASS", "PASSED"))
        self.assertEqual([entry["status"] for entry in parent["state_results"]], ["PASS"] * 3)
        self.assertNotEqual(first["run_id"], fixed["run_id"])
        self.assertEqual(fixture.session.call("gargli_status", {"run_id":first["run_id"]})["result"],
                         first["result"])
