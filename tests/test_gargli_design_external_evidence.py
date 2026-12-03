"""Verify the measured packet independently of Playwright and its trusted deployment checker."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gargli import adapters, design_browser, design_controls, design_external, inputs
from test_gargli_browser import png


class ExternalDesignEvidence(unittest.TestCase):
    identity = {"service": "cms", "environment": "dev", "snapshot": "a" * 64, "deployment": "b" * 64}
    document = "1" * 64
    route = "2" * 64

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "ref.html").write_text("<main></main>")
        self.case = {"id": "one", "region": "body", "viewport": {"width": 160, "height": 120},
                     "max_changed_fraction": 0, "geometry_tolerance_px": 0}
        self.hash = inputs.inventory(self.root, ["ref.html"])
        self.batch = self.start()
        self.responses = [{"url_sha256": self.document, "status": 200, "resource_type": "document",
                           "service_identity": self.identity},
                          {"url_sha256": "3" * 64, "status": 200, "resource_type": "xhr",
                           "service_identity": self.identity}]

    def start(self):
        ctx = design_external.invocation(self.root, ["ref.html"], self.hash, [self.case])
        _, batch = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        return batch

    def frame(self, rgb=b"abc", *, control="button"):
        states = dict.fromkeys(design_controls._STATES)
        states["exposed"] = True
        element = {"role": control, "name": "Private", "identity": ["", ""], "states": states,
                   "capabilities": {"tab_index": 0, "inert": False}}
        return design_browser._Observation(
            {"x": 0, "y": 0, "width": 4, "height": 2}, None, [element], {"x": 0, "y": 0},
            {"scrollWidth": 4, "scrollHeight": 2}, False, {}, True, [[0, 0, 4, 2]], png_bytes=png(rgb))

    def record(self, *, current=None, responses=None, **overrides):
        args = {"service_identity": self.identity, "target_url_sha256": self.route,
                "document_url_sha256": self.document, "viewport": self.case["viewport"],
                "response_evidence": self.responses if responses is None else responses}
        return design_external.record(self.batch.request, "one", self.frame(), current or self.frame(),
                                      **{**args, **overrides})

    def project(self, row, batch=None):
        result, = list(adapters._case_rows({"cases": [row]}, {}, {"one"}, None, None,
                                            self.identity, design_batch=batch or self.batch))
        return result

    def test_native_score_keeps_only_scoped_public_receipts(self):
        _, status, code, _, extra = self.project(self.record())
        self.assertEqual((status, code), ("PASS", "DESIGN_MATCH"))
        self.assertEqual(extra["external_design"]["response_evidence"], self.responses)
        self.assertNotIn("Private", json.dumps(extra))
        self.assertNotIn("ref.html", json.dumps(extra["external_design"]))

    def test_control_error_fails_with_identical_pixels(self):
        _, status, _, _, extra = self.project(self.record(current=self.frame(control="switch")))
        self.assertEqual(status, "FAIL")
        self.assertEqual(extra["visual_evidence"]["changed_pixels"], 0)
        self.assertFalse(extra["visual_evidence"]["controls_match"])

    def test_report_metrics_cannot_suppress_real_pixel_mismatch(self):
        row = self.record(current=self.frame(b"XYZ"))
        row["metrics"] = {"changed_fraction": 0}
        _, status, _, _, extra = self.project(row)
        self.assertEqual(status, "FAIL")
        self.assertEqual(extra["visual_evidence"]["threshold"]["observed"], 1)

    def test_missing_document_wrong_instance_malformed_or_stale_observation(self):
        for label, responses in (("missing", []), ("shell", [self.responses[1]]),
                                 ("wrong-document", [{**self.responses[0], "url_sha256": self.route}]),
                                 ("mixed", [self.responses[0], {**self.responses[1], "service_identity":
                                           {**self.identity, "snapshot": "c" * 64}}]),
                                 ("error", [{**self.responses[0], "status": 401}])):
            with self.subTest(label):
                self.batch = self.start()
                self.assertEqual(self.project(self.record(responses=responses))[1:3],
                                 ("UNVERIFIED", "DESIGN_EXTERNAL_NOT_OBSERVED"))
        self.batch = self.start()
        row = self.record()
        for label, revised in (("bare-pass", {**row, "status": "PASS"}),
                               ("case-swap", {**row, "design_observation":
                                             {**row["design_observation"], "case_sha256": self.hash}})):
            with self.subTest(label):
                self.assertEqual(self.project(revised)[1], "UNVERIFIED")
        self.assertEqual(self.project(row, self.start())[1], "UNVERIFIED")

    def test_tamper_with_hash_and_malformed_png(self):
        row = self.record()
        evidence_dir = Path(self.batch.request["evidence_root"])
        packet, = evidence_dir.glob("*.json")
        data = json.loads(packet.read_bytes())
        data["current"]["png"] = "A" * 64
        packet.write_text(json.dumps(data))
        self.assertEqual(self.project(row)[1], "UNVERIFIED")
        row["design_observation"]["packet_sha256"] = hashlib.sha256(packet.read_bytes()).hexdigest()
        self.assertEqual(self.project(row)[1], "UNVERIFIED")

    def test_foreign_viewport_and_missing_declared_action(self):
        self.assertEqual(self.project(self.record(viewport={"width": 320, "height": 200}))[1], "UNVERIFIED")
        self.case = {**self.case, "actions": [{"kind": "focus"}]}
        self.batch = self.start()
        self.assertEqual(self.project(self.record())[1], "UNVERIFIED")

    def test_sideloaded_packet_symlink_cannot_supply_observation(self):
        row = self.record()
        packet, = Path(self.batch.request["evidence_root"]).glob("*.json")
        other = self.root / "foreign.json"
        packet.rename(other)
        packet.symlink_to(other)
        self.assertEqual(self.project(row)[1], "UNVERIFIED")

    def test_data_and_pixel_budgets_fail_closed(self):
        with patch.object(design_external, "BATCH_LIMIT", 1), self.assertRaises(ValueError):
            self.record()
        row = self.record()
        self.batch.remaining_pixels = 8  # exactly one side of a four-by-two pair
        self.assertEqual(self.project(row)[1], "UNVERIFIED")

    def test_staged_source_mutation_invalidates_invocation_on_exit(self):
        with self.assertRaises(design_external.ReferenceUnavailable):
            with design_external.invocation(self.root, ["ref.html"], self.hash, [self.case]) as (_, batch):
                (Path(batch.request["reference_root"]) / "ref.html").write_text("replaced")

    def test_absent_or_replaced_original_prevents_invocation(self):
        (self.root / "ref.html").write_text("changed")
        with self.assertRaises(ValueError):
            self.start()
