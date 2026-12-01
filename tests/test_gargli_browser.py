"""Playwright JSON browser receipts, context, renderer inputs and visual evidence."""
import base64
import hashlib
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

from gargli.adapters import run_checker
from gargli.png import ComparisonBudget


def attachment(name, mime, body):
    return {"name": name, "contentType": mime, "body": base64.b64encode(body).decode("ascii")}


def png_chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def png(rgb=b"\x01\x11\x21", *, width=4, height=2, filter_type=0, tail=b""):
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    scanlines = (bytes([filter_type]) + rgb * width) * height
    return (b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", header)
            + png_chunk(b"IDAT", zlib.compress(scanlines + tail)) + png_chunk(b"IEND", b""))


class BrowserReportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.target = self.root / "cart.html"
        self.target.write_bytes(b"<title>Cart</title>")
        self.assertion = {"screen": "cart", "state": "empty", "viewport": {"width": 4, "height": 2}}
        self.binding = {"target": "cart.html", **self.assertion}
        self.receipt = {**self.assertion, "target_sha256": hashlib.sha256(self.target.read_bytes()).hexdigest()}
        self.context = attachment("gargli-browser", "application/json", json.dumps(self.receipt).encode())
        self.spec = {"format": "playwright-browser", "argv": [sys.executable, "-c",
                     "import sys;sys.stdout.buffer.write(open('report.json', 'rb').read())"]}

    def result(self, attachments, *, attempt=None, tests=None, browser=True, browser_hashes=None):
        attempt = {"status": "passed", "retry": 0, "attachments": attachments, **(attempt or {})}
        status = {"passed": "expected", "failed": "unexpected", "skipped": "skipped"}[attempt["status"]]
        test = {"status": status, "expectedStatus": "passed", "results": [attempt]}
        report = {"errors": [], "suites": [{"specs": [{"title": "cart behavior", "tests": tests or [test]}]}]}
        (self.root / "report.json").write_text(json.dumps(report))
        cases = {"cart behavior": self.binding} if browser else None
        return run_checker(self.spec, ["cart behavior"], self.root, browser_cases=cases,
                           browser_hashes=browser_hashes)["cases"]["cart behavior"]

    def test_pass_and_observed_assertion_failure_without_a_screenshot(self):
        for attempt, status in [({"status": "passed"}, "PASS"),
                                ({"status": "failed", "error": {"message": "Button still disabled"}}, "FAIL")]:
            with self.subTest(attempt=attempt):
                row = self.result([self.context], attempt=attempt)
                self.assertEqual(row["status"], status)
                evidence = row["browser_evidence"]
                self.assertEqual(evidence["target_sha256"], self.receipt["target_sha256"])
                self.assertEqual(evidence["state"], "empty")
                self.assertNotIn("screenshot_sha256", evidence)
                self.assertNotIn("progress_metrics", row)
                if status == "FAIL":
                    self.assertIn("Button still disabled", row["observed"])

    def test_requires_observed_registered_context(self):
        for key, value, code in [
            ("screen", "checkout", "BROWSER_CONTEXT_MISMATCH"),
            ("state", "full", "BROWSER_CONTEXT_MISMATCH"),
            ("viewport", {"width": 4.0, "height": 2}, "INVALID_BROWSER_EVIDENCE"),
            ("viewport", {"width": 2, "height": 2}, "BROWSER_CONTEXT_MISMATCH"),
            ("target_sha256", "abc", "INVALID_BROWSER_EVIDENCE"),
            ("target_sha256", "0" * 64, "BROWSER_TARGET_MISMATCH"),
        ]:
            with self.subTest(key=key, value=value):
                encoded = json.dumps({**self.receipt, key: value}).encode()
                row = self.result([attachment("gargli-browser", "application/json", encoded)])
                self.assertEqual((row["status"], row["code"]), ("UNVERIFIED", code))
                if code == "BROWSER_CONTEXT_MISMATCH":
                    self.assertIn("at 4x2", row["observed"])
                elif code == "BROWSER_TARGET_MISMATCH":
                    self.assertIn(value, row["observed"])
                    self.assertIn(self.receipt["target_sha256"], row["observed"])
        self.target.write_text("another document")
        self.assertEqual(self.result([self.context])["code"], "BROWSER_TARGET_MISMATCH")

    def test_invalid_receipt_never_promotes_assertions(self):
        duplicate = json.dumps(self.receipt).replace('"state":', '"state":"wrong", "state":')
        for values in ([], [self.context, self.context], [dict(self.context, path="outside")],
                       [dict(self.context, body="not base64")], [dict(self.context, contentType="text/plain")],
                       [attachment("gargli-browser", "application/json", duplicate.encode())],
                       [attachment("gargli-browser", "application/json", br'{"\udfff":1,"\udfff":2}')],
                       [attachment("gargli-browser", "application/json", b"x" * 16500)]):
            with self.subTest(count=len(values)):
                row = self.result(values)
                self.assertEqual(row["code"], "INVALID_BROWSER_EVIDENCE")
                row["observed"].encode("utf-8")
        self.assertEqual(self.result([self.context], browser=False)["code"], "MISSING_BROWSER_CONTRACT")
        self.assertEqual(self.result([], attempt={"status":"skipped"})["code"], "CASE_SKIPPED")
        self.assertEqual(self.result([self.context], attempt={"retry":1})["code"], "AMBIGUOUS_ATTEMPT")
        repeated = {"status":"expected","expectedStatus":"passed","results":[
            {"status":"passed","retry":0,"attachments":[self.context]}]}
        duplicate_title = self.result([], tests=[repeated, repeated])
        self.assertEqual(duplicate_title["code"], "AMBIGUOUS_CASE")
        self.assertNotIn("browser_evidence", duplicate_title)

    def test_visual_reference_and_actual_png_hashes(self):
        reference = png()
        self.binding["reference"] = "approved.png"
        (self.root / "approved.png").write_bytes(reference)
        for image, status in [(reference, "PASS"), (png(b"\xff\x00\x12"), "FAIL")]:
            with self.subTest(status=status):
                row = self.result([self.context, attachment("gargli-screenshot", "image/png", image)])
                self.assertEqual(row["status"], status)
                self.assertEqual(row["browser_evidence"]["screenshot_sha256"], hashlib.sha256(image).hexdigest())
                self.assertEqual(row["browser_evidence"]["reference_sha256"], hashlib.sha256(reference).hexdigest())
                self.assertEqual(row["progress_metrics"], {"pixel_difference_fraction": {
                    "value": 0 if status == "PASS" else 1, "direction": "minimize", "min_delta": 0.001}})
                if status == "FAIL":
                    self.assertEqual(row["code"], "VISUAL_MISMATCH")

    def test_visual_localization_and_checker_bounds_bind_both_images(self):
        reference, current = png(), png(b"rgb")
        (self.root / "approved.png").write_bytes(reference)
        self.binding["reference"] = "approved.png"
        shot = attachment("gargli-screenshot", "image/png", current)
        rect = {"x": 0, "y": 0, "width": 1, "height": 1}
        report = {"viewport": self.receipt["viewport"], "reference_sha256": hashlib.sha256(reference).hexdigest(),
                  "current_sha256": hashlib.sha256(current).hexdigest(), "elements": [
                      {"label": "cart button", "reference": rect, "current": dict(rect, x=1, width=2)}]}

        def observe(data):
            att = attachment("gargli-elements", "application/json", json.dumps(data).encode())
            return self.result([self.context, shot, att])

        valid = observe(report)
        self.assertEqual(valid["code"], "VISUAL_MISMATCH")
        visual = valid["visual_evidence"]
        self.assertEqual(visual["source"], "browser")
        self.assertEqual(visual["changed_pixels"], 8)
        self.assertEqual(visual["bbox"], {"x": 0, "y": 0, "width": 4, "height": 2})
        self.assertEqual(visual["element_source"], "checker")
        self.assertEqual(visual["elements"][0]["offset"], {"x": 1, "y": 0, "width": 1, "height": 0})
        self.assertEqual(set(visual["previews"]), {"current", "reference", "diff"})
        self.assertNotIn("visual_evidence", valid["browser_evidence"])
        for change in ({"reference_sha256": "0"*64}, {"current_sha256": "f"*64},
                       {"viewport": {"width": 4.0, "height": 2}}, {"elements": [{"label": "unbound"}]}):
            with self.subTest(change=change):
                invalid = observe({**report, **change})
                self.assertEqual(invalid["code"], "VISUAL_MISMATCH")
                self.assertEqual(invalid["visual_evidence"]["bbox"], visual["bbox"])
                self.assertEqual(invalid["visual_evidence"]["elements_issue"], "INVALID_ELEMENT_OBSERVATION")
                self.assertNotIn("elements", invalid["visual_evidence"])

    def test_equal_pixels_cannot_pass_a_different_reference_encoding(self):
        # All-black RGB rows remain zeros under Sub; the PNG file digests differ.
        reference = png(bytes(3))
        different_encoding = png(bytes(3), filter_type=1)
        self.binding["reference"] = "approved.png"
        (self.root / "approved.png").write_bytes(reference)
        attachments = [self.context, attachment("gargli-screenshot", "image/png", different_encoding)]
        result = self.result(attachments)
        self.assertEqual((result["status"], result["code"]), ("FAIL", "VISUAL_MISMATCH"))
        self.assertEqual(result["progress_metrics"]["pixel_difference_fraction"]["value"], 0)
        with patch("gargli.adapters.ComparisonBudget", return_value=ComparisonBudget(0)):
            result = self.result(attachments)
        self.assertEqual((result["status"], result["code"]), ("FAIL", "VISUAL_MISMATCH"))
        self.assertNotIn("progress_metrics", result)
        self.assertEqual(result["browser_evidence"]["progress_metrics_issue"], "PIXEL_COMPARISON_BUDGET")

    def test_missing_invalid_or_wrong_dimensions_are_unverified(self):
        self.binding["reference"] = "approved.png"
        ref = self.root / "approved.png"
        ref.write_bytes(png())
        shot = attachment("gargli-screenshot", "image/png", png())
        for images in [[], [shot,shot], [dict(shot, path="outside")],
                       [dict(shot, contentType="text/plain")]]:
            self.assertEqual(self.result([self.context, *images])["status"], "UNVERIFIED")
        for data in [b"bad", png()[:-2], png() + b"junk", png(width=5), png(filter_type=7),
                     png(tail=b"x" * 1024), png()[:29]+b"XXXX"+png()[33:]]:
            with self.subTest(size=len(data)):
                self.assertEqual(self.result([self.context, attachment("gargli-screenshot", "image/png", data)])["code"],
                                 "INVALID_BROWSER_EVIDENCE")
        ref.unlink()
        self.assertEqual(self.result([self.context,shot])["status"], "UNVERIFIED")
        ref.write_bytes(b"invalid reference")
        self.assertEqual(self.result([self.context,shot])["status"], "UNVERIFIED")
        ref.unlink()
        ref.symlink_to(self.target)
        self.assertEqual(self.result([self.context,shot])["status"], "UNVERIFIED")

    def test_target_and_visual_follow_pre_dispatch_inventory(self):
        # Both receipt and files visible during normalization describe B.
        # The accepted submission's inventories describe A or no file.
        self.binding["reference"] = "approved.png"
        reference = png()
        (self.root / "approved.png").write_bytes(reference)
        attachments = [self.context, attachment("gargli-screenshot", "image/png", reference)]
        matching = {"cart.html": self.receipt["target_sha256"],
                    "approved.png": hashlib.sha256(reference).hexdigest()}
        self.assertEqual(self.result(attachments, browser_hashes=matching)["status"], "PASS")
        for path, digest, code in (
            ("cart.html", hashlib.sha256(b"previous document").hexdigest(), "BROWSER_TARGET_MISMATCH"),
            ("cart.html", None, "BROWSER_TARGET_UNAVAILABLE"),
            ("approved.png", hashlib.sha256(png(b"rgb")).hexdigest(), "VISUAL_REFERENCE_CHANGED"),
            ("approved.png", None, "VISUAL_REFERENCE_UNAVAILABLE"),
        ):
            with self.subTest(path=path, digest=digest):
                pinned = {**matching, path: digest}
                row = self.result(attachments, browser_hashes=pinned)
                self.assertEqual((row["status"], row["code"]), ("UNVERIFIED", code))
                self.assertNotIn("progress_metrics", row)
        self.assertEqual(self.result(attachments, browser_hashes={})["code"], "BROWSER_TARGET_UNAVAILABLE")
