"""The repair controller only receives measurements linked to actual checker evidence."""
import json
from pathlib import Path
import stat
import struct
import sys
import tempfile
import unittest
import zlib

from gargli import inputs, png
from gargli.adapters import run_checker, validate_checker


class CheckerMetricsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.spec = {"format": "cases-json", "argv": [sys.executable, "check.py"]}
        self.defs = {"difference": {"direction": "minimize", "min_delta": 0.01},
                     "coverage": {"direction": "maximize", "min_delta": 1}}
        self.row = {"id": "view", "status": "FAIL", "observed": '{"difference":0.2}'}

    def run_rows(self, rows, *, configured=True, exit_code=0):
        return self.run_json(json.dumps({"cases": rows}), configured, exit_code)

    def run_json(self, payload, configured, exit_code):
        (self.root / "check.py").write_text(f"print({payload!r})\nraise SystemExit({exit_code})\n")
        spec = self.spec.copy()
        if configured:
            spec["progress_metrics"] = self.defs
        return run_checker(spec, ["view"], self.root)["cases"]["view"]

    def test_normalizes_declared_values_only_and_never_promotes_to_pass(self):
        row = dict(self.row, metrics={"difference": 0, "coverage": 42.5, "injected": 3})
        result = self.run_rows([row], exit_code=1)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["progress_metrics"], {
            "difference": {**self.defs["difference"], "value": 0},
            "coverage": {**self.defs["coverage"], "value": 42.5}})
        self.assertTrue(result["evidence"].startswith("stdout:sha256:"))
        self.assertNotIn("progress_metrics", self.run_rows([row], configured=False))
        self.assertNotIn("progress_metrics", self.run_rows([self.row]))
        self.assertNotIn("progress_metrics", self.run_rows([dict(self.row, metrics={"injected": 0})]))

    def test_invalid_optional_values_preserve_observed_verdict_but_withhold_metrics(self):
        for value in (True, "0.5", 2**53, None, [], {"value": 9}):
            with self.subTest(value=value):
                row = dict(self.row, metrics={"difference": value, "coverage": 1})
                result = self.run_rows([row])
                self.assertEqual((result["status"], result["progress_metrics_issue"]), ("FAIL", "INVALID_METRICS"))
                self.assertNotIn("progress_metrics", result)
        # JSON exponent overflows binary64, yet is syntactically valid JSON.
        text = json.dumps({"cases": [dict(self.row, metrics={"difference": "HUGE"})]})
        self.assertEqual(self.run_json(text.replace('"HUGE"', "1e999"), True, 0)["progress_metrics_issue"],
                         "INVALID_METRICS")
        self.assertEqual(self.run_json(text.replace('"HUGE"', "NaN"), True, 0)["code"], "INVALID_REPORT")

    def test_unverified_duplicate_missing_and_nonzero_pass_supply_no_measurement(self):
        row = dict(self.row, metrics={"difference": 0.3})
        for rows, code, exit_code in (
                ([row, row], "AMBIGUOUS_CASE", 0), ([], "CASE_MISSING", 0),
                ([dict(row, status="SKIP")], "CASE_SKIPPED", 0),
                ([dict(row, status="PASS")], "CHECKER_EXIT", 1),
                ([dict(row, observed="")], "MISSING_OBSERVATION", 0)):
            with self.subTest(code=code):
                result = self.run_rows(rows, exit_code=exit_code)
                self.assertEqual((result["status"], result["code"]), ("UNVERIFIED", code))
                self.assertNotIn("progress_metrics", result)

    def test_config_file_retains_legacy_identity_and_freezes_only_explicit_options(self):
        spec = {**self.spec, "version": "1", "target_mode": "local-process"}
        base = {"task": "test", "root": ".", "target": ["target"], "baseline": ["spec"],
                "environment": "test", "checkers": {"qa": spec}}
        path = self.root / "gargli.json"
        path.write_text(json.dumps(base))
        original, _, original_specs = inputs.settings(path)
        self.assertEqual(original, base)
        self.assertNotIn("progress_metrics", original_specs["qa"])
        updated = dict(base, repair={"patience": 3}, checkers={"qa": dict(spec, progress_metrics=self.defs)})
        path.write_text(json.dumps(updated))
        actual, _, specs = inputs.settings(path)
        self.assertEqual(actual, updated)
        self.assertEqual(specs["qa"]["progress_metrics"], self.defs)
        for malformed in (None, {"max_revisions": True}, {"patience": 0}, {"unused": 1}):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                path.write_text(json.dumps(dict(base, repair=malformed)))
                inputs.settings(path)

    def test_invalid_metric_declarations(self):
        valid = self.defs["difference"]
        cases = [None, {}, {"bad key": valid}, {"foo": dict(valid, target=0)},
                 {"foo": {"direction": "minimize"}}, {"foo": dict(valid, direction="either")},
                 {f"key{i}": valid for i in range(17)}]
        cases += [{"foo": dict(valid, min_delta=value)}
                  for value in (True, 0, -1, 2**53, "1", None, float("inf"), float("nan"))]
        for value in cases:
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_checker(dict(self.spec, progress_metrics=value))
        with self.assertRaisesRegex(ValueError, "cases-json"):
            validate_checker(dict(self.spec, format="playwright-browser", progress_metrics=self.defs))


def encoded_png(scanlines, color):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    header = struct.pack(">IIBBBBB", 2, 2, 8, color, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(scanlines)) + chunk(b"IEND", b"")


class PixelMetricsTests(unittest.TestCase):
    viewport = {"width": 2, "height": 2}

    def parse(self, first, second, color=2):
        return png.parse(encoded_png(bytes(first + second), color), self.viewport)

    def test_all_png_filters_preserve_opaque_rgb_samples(self):
        # Known filtered rows for source (grayscale values represented in R,G,B):
        # [10,20] / [27,15]. The second row exercises diagonal prediction.
        def rows(method, a, b, c, d):
            return self.parse([method] + [a]*3 + [b]*3, [method] + [c]*3 + [d]*3)
        rgb = rows(0, 10, 20, 27, 15)
        other_encodings = [rows(1, 10, 10, 27, 244), rows(2, 10, 20, 17, 251),
                           rows(3, 10, 15, 22, 248), rows(4, 10, 10, 17, 244)]
        rgba = self.parse([0, 10,10,10,255, 20,20,20,255],
                          [0, 27,27,27,255, 15,15,15,255], color=6)
        for other in [*other_encodings, rgba]:
            with self.subTest(sha=other.sha256):
                self.assertNotEqual(other.sha256, rgb.sha256)
                self.assertEqual(png.ComparisonBudget().difference_fraction(rgb, other), 0)

    def test_one_channel_or_alpha_change_counts_one_pixel_each(self):
        rgb = self.parse([0, 1,2,3, 4,5,6], [0, 7,8,9, 10,11,12])
        rgba = self.parse([0, 1,2,3,254, 4,5,6,255], [0, 7,8,9,255, 10,11,13,255], color=6)
        budget = png.ComparisonBudget(4)
        self.assertEqual(budget.difference_fraction(rgb, rgba), 0.5)
        self.assertIsNone(budget.difference_fraction(rgb, rgba))
        self.assertEqual(budget.difference_fraction(rgb, rgb), 0)


class InventoryCopyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name) / "project"
        self.copy = Path(temp.name) / "copy"
        self.project.mkdir()
        self.copy.mkdir(mode=0o700)
        (self.project / "src/empty").mkdir(parents=True)
        (self.project / "src/tool").write_bytes(b"abc" * 50000)
        (self.project / "src/tool").chmod(0o751)

    def test_overlapping_selections_and_file_modes(self):
        paths = ["src/tool", "src"]
        selected = {"src/tool": None}
        fingerprint = inputs.inventory(self.project, paths, copy_to=self.copy, selected_files=selected)
        self.assertEqual(fingerprint, inputs.inventory(self.project, paths))
        self.assertEqual(fingerprint, inputs.inventory(self.copy, paths))
        self.assertEqual(stat.S_IMODE((self.copy / "src/tool").stat().st_mode), 0o751)
        self.assertTrue((self.copy / "src/empty").is_dir())
        self.assertEqual(len(selected["src/tool"]), 64)
        with self.assertRaisesRegex(ValueError, "empty"):
            inputs.inventory(self.project, paths, copy_to=self.copy)

    def test_capture_rejects_symlink_parent_privileged_file_and_nested_destination(self):
        (self.project / "alias").symlink_to(self.project / "src", target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            inputs.inventory(self.project, ["alias/tool"], copy_to=self.copy)
        (self.project / "src/tool").chmod(0o1751)
        with self.assertRaisesRegex(ValueError, "privileged or sticky"):
            inputs.inventory(self.project, ["src/tool"], copy_to=self.copy)
        with self.assertRaisesRegex(ValueError, "itself"):
            inputs.inventory(self.project, ["src"], copy_to=self.project / "src/empty")
