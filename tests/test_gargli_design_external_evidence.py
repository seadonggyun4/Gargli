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
            {"scrollWidth": 4, "scrollHeight": 2}, False, {}, True, [[0, 0, 4, 2]], png_bytes=png(rgb), position_space="document")

    def record(self, *, reference=None, current=None, responses=None, **overrides):
        args = {"service_identity": self.identity, "target_url_sha256": self.route,
                "document_url_sha256": self.document, "viewport": self.case["viewport"],
                "response_evidence": self.responses if responses is None else responses}
        return design_external.record(self.batch.request, "one", reference or self.frame(), current or self.frame(),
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

    def surface_case(self, **options):
        self.case.update(reference_selector="article", target_selector="section",
                         content_surface={"reference_selector":"main", "target_selector":"#business",
                                          "preserve_regions":["topbar"], **options})
        self.batch = self.start()

    def surface_frame(self, root_x, offset=0):
        frame = self.frame()
        frame.position_space, frame.content_origin = "content", None
        frame.box["x"] = offset
        region = {**frame.box, "x":root_x + offset, "y":12}
        frame.surface_evidence = {"root": {**region, "x": root_x, "width":20},
                                  "region":region, "scroll":{"x":0,"y":4},
                                  "clip":{**region,"y":16}, "preserve_regions":["topbar"],
                                  "whole_surface":False, "shell_presence":{"topbar":1}}
        return frame

    def rewrite_packet(self, row, mutate):
        packet, = Path(self.batch.request["evidence_root"]).glob("*.json")
        data = json.loads(packet.read_bytes())
        mutate(data)
        packet.write_text(json.dumps(data))
        row["design_observation"]["packet_sha256"] = hashlib.sha256(packet.read_bytes()).hexdigest()

    def test_deployed_content_origin_and_true_one_pixel_difference(self):
        for offset, expected in ((0, "PASS"), (1, "FAIL")):
            with self.subTest(offset=offset):
                self.surface_case()
                row = self.record(reference=self.surface_frame(18), current=self.surface_frame(30, offset))
                _, status, _, _, extra = self.project(row)
                self.assertEqual(status, expected)
                self.assertEqual(extra["visual_evidence"]["position_space"],
                                 {"reference":"content", "current":"content"})
                self.assertEqual(extra["visual_evidence"]["changed_pixels"], 0)

    def test_shell_presence_binds_each_count_to_the_registered_side(self):
        for absent_side in ("reference", "target"):
            for count in (1, 64):
                with self.subTest(absent=absent_side, visible_count=count):
                    self.surface_case(preserve_regions=["topbar", "sidebar"], absent_regions={absent_side: ["topbar"]})
                    reference, target = self.surface_frame(18), self.surface_frame(30)
                    for side, frame in (("reference", reference), ("target", target)):
                        frame.surface_evidence.update(preserve_regions=["topbar", "sidebar"],
                                                      shell_presence={"topbar": 0 if side == absent_side else count,
                                                                      "sidebar": 1})
                    self.assertEqual(self.project(self.record(reference=reference, current=target))[1], "PASS")

    def test_declared_absence_rejects_visible_shell_and_unreviewed_absence(self):
        for side, counts in (("reference", {"topbar": 1}), ("current", {"topbar": 0})):
            with self.subTest(side=side, counts=counts):
                self.surface_case(absent_regions={"reference": ["topbar"]})
                reference = self.surface_frame(18)
                reference.surface_evidence["shell_presence"] = {"topbar": 0}
                row = self.record(reference=reference, current=self.surface_frame(30))
                self.rewrite_packet(row, lambda p: p[side]["surface_evidence"].update(shell_presence=counts))
                self.assertEqual(self.project(row)[1:3], ("UNVERIFIED", "DESIGN_EXTERNAL_NOT_OBSERVED"))

    def test_surface_packet_rejects_missing_extra_or_invalid_shell_counts(self):
        for side in ("reference", "current"):
            for counts in ({}, None, [], {"extra": 1}, {"topbar": 1, "extra": 1},
                           {"topbar": True}, {"topbar": False}, {"topbar": -1}, {"topbar": 65},
                           {"topbar": 1.0}, {"topbar": "1"}, {"topbar": 0}):
                with self.subTest(side=side, counts=counts):
                    self.surface_case()
                    row = self.record(reference=self.surface_frame(18), current=self.surface_frame(30))
                    self.rewrite_packet(row, lambda p: p[side]["surface_evidence"].update(shell_presence=counts))
                    self.assertEqual(self.project(row)[1:3], ("UNVERIFIED", "DESIGN_EXTERNAL_NOT_OBSERVED"))

    def test_whole_document_and_scoped_print_can_differ_across_sides(self):
        for document_selector in ("body", "html", ":root"):
            with self.subTest(document_selector=document_selector):
                self.surface_case()
                self.case.update(reference_selector=document_selector, target_selector="#business")
                self.batch = self.start()
                reference, target = self.surface_frame(18), self.surface_frame(30)
                for frame in (reference, target):
                    frame.surface_evidence["root"] = dict(frame.surface_evidence["region"])
                reference.surface_evidence["whole_surface"] = True
                self.assertEqual(self.project(self.record(reference=reference, current=target))[1], "PASS")

    def test_viewport_position_survives_different_content_origins(self):
        def panel(root_x, x):
            frame = self.surface_frame(root_x)
            frame.position_space = "viewport"
            frame.box.update(x=x, y=12)
            frame.surface_evidence["region"]["x"] = x
            frame.surface_evidence["clip"]["x"] = x
            return frame
        for x, verdict in ((32, "PASS"), (33, "FAIL")):
            with self.subTest(viewport_x=x):
                self.surface_case()
                row = self.record(reference=panel(18, 32), current=panel(30, x))
                self.assertEqual(self.project(row)[1], verdict)

    def test_fixed_region_must_fit_entire_viewport_even_with_consistent_crop(self):
        def fixed_at(x, y):
            frame = self.surface_frame(18)
            frame.position_space = "viewport"
            frame.box.update(x=x, y=y)
            evidence = frame.surface_evidence
            evidence["region"].update(x=x, y=y)
            evidence["scroll"].update(x=4, y=4)
            evidence["clip"].update(x=x+4, y=y+4)
            return frame
        # Each 4x2 PNG still agrees exactly with its clip in the 160x120 case.
        for x, y, expected in ((0, 0, "PASS"), (156, 118, "PASS"),
                               (-1, 0, "UNVERIFIED"), (157, 0, "UNVERIFIED"),
                               (0, -1, "UNVERIFIED"), (0, 119, "UNVERIFIED")):
            for side in ("reference", "current"):
                with self.subTest(origin=(x, y), side=side):
                    self.surface_case()
                    valid = fixed_at(x, y) if expected == "PASS" else fixed_at(0, 0)
                    frames = {"reference": valid, "current": valid, side: fixed_at(x, y)}
                    _, status, code, _, _ = self.project(self.record(**frames))
                    self.assertEqual(status, expected)
                    if expected == "UNVERIFIED":
                        self.assertEqual(code, "DESIGN_EXTERNAL_NOT_OBSERVED")

    def test_content_packet_rejects_missing_or_inconsistent_evidence_on_each_side(self):
        for side in ("reference", "current"):
            for label, mutate in (
                ("missing", lambda f: f.pop("surface_evidence")),
                ("missing-presence", lambda f: f["surface_evidence"].pop("shell_presence")),
                ("document", lambda f: f.update(position_space="document")),
                ("masked-retained-shell", lambda f: f.update(masked=True)),
                ("hybrid", lambda f: f.update(origin={"x":18,"y":12})),
                ("region", lambda f: f["surface_evidence"]["region"].update(x=45)),
                ("clip", lambda f: f["surface_evidence"]["clip"].update(x=0)),
                ("scroll", lambda f: f["surface_evidence"]["scroll"].update(y=0)),
                ("oversize-root", lambda f: f["surface_evidence"]["root"].update(x=10**400)),
                ("partial", lambda f: f["surface_evidence"]["clip"].update(width=3)),
                ("unpreserved", lambda f: f["surface_evidence"].update(preserve_regions=[])),
                ("whole", lambda f: f["surface_evidence"].update(whole_surface=True)),
            ):
                with self.subTest(side=side, label=label):
                    self.surface_case()
                    row = self.record(reference=self.surface_frame(18), current=self.surface_frame(30))
                    self.rewrite_packet(row, lambda packet: mutate(packet[side]))
                    self.assertEqual(self.project(row)[1:3], ("UNVERIFIED", "DESIGN_EXTERNAL_NOT_OBSERVED"))

    def test_undeclared_content_frame_cannot_change_position_or_grade(self):
        row = self.record(reference=self.surface_frame(18), current=self.surface_frame(30))
        self.assertEqual(self.project(row)[1:3], ("UNVERIFIED", "DESIGN_EXTERNAL_NOT_OBSERVED"))

    def test_public_v1_receipt_retains_independent_pixels_but_lacks_a_position_frame(self):
        def legacy(packet):
            packet["version"] = 1
            for side in ("reference", "current"):
                packet[side].pop("position_space")
        for rgb, status in ((b"abc", "UNVERIFIED"), (b"XYZ", "FAIL")):
            with self.subTest(rgb=rgb):
                self.batch = self.start()
                row = self.record(current=self.frame(rgb))
                self.rewrite_packet(row, legacy)
                self.assertEqual(self.project(row)[1], status)

    def test_external_packet_requires_explicit_valid_position_measurements(self):
        for invalid in ("old-version", "missing", "invalid", "viewport-with-main", "unknown"):
            with self.subTest(invalid=invalid):
                self.batch = self.start()
                row = self.record()
                packet, = Path(self.batch.request["evidence_root"]).glob("*.json")
                data = json.loads(packet.read_bytes())
                current = data["current"]
                if invalid == "old-version":
                    data["version"] = 1
                elif invalid == "missing":
                    del current["position_space"]
                elif invalid == "unknown":
                    current.update(position_space="unknown", origin=None)
                else:
                    current["position_space"] = "viewport" if invalid == "viewport-with-main" else "elsewhere"
                packet.write_text(json.dumps(data))
                row["design_observation"]["packet_sha256"] = hashlib.sha256(packet.read_bytes()).hexdigest()
                _, status, code, _, extra = self.project(row)
                self.assertEqual(status, "UNVERIFIED")
                self.assertEqual(code, "DESIGN_POSITION_UNVERIFIED" if invalid == "unknown"
                                 else "DESIGN_EXTERNAL_NOT_OBSERVED")
                self.assertNotIn("progress_metrics", extra)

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
