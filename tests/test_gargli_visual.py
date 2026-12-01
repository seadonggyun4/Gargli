"""Grounded visual repair evidence is bounded and independent of acceptance."""
import base64
import copy
import hashlib
import json
from pathlib import Path
import random
import struct
import sys
import tempfile
import unittest
import zlib

from gargli import png, visual
from gargli.adapters import run_checker


def image(rows, width, height, color=2):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(b"\0" + row for row in rows))) + chunk(b"IEND", b""))


def rect(x, y, w, h):
    return dict(x=x, y=y, width=w, height=h)


def make_views(width, height, changed):
    reference = [b"\0\0\0" * width for _ in range(height)]
    current = [bytearray(row) for row in reference]
    mask = [bytearray(width) for _ in range(height)]
    for x, y in changed:
        current[y][x * 3] = 255
        mask[y][x] = 255
    return (image(reference, width, height), image(current, width, height), image(mask, width, height, 0))


def validate(record, budget=None, with_previews=True):
    return visual.reported(record, budget or visual.PreviewBudget(), with_previews=with_previews)


class LocalizationTests(unittest.TestCase):
    def test_two_separate_differences_have_exact_coordinates_and_mask(self):
        width, height = 128, 80
        pixels = [(0, 0), (127, 79), (126, 79)]
        expected, actual, mask = make_views(width, height, pixels)
        viewport = dict(width=width, height=height)
        result = png.ComparisonBudget().compare(png.parse(actual, viewport), png.parse(expected, viewport),
                                                with_previews=True)
        self.assertEqual(result["source"], "browser")
        self.assertEqual(result["bbox"], rect(0, 0, 128, 80))
        self.assertEqual(result["changed_pixels"], 3)
        self.assertEqual(result["patches"], [
            dict(rect(126, 79, 2, 1), changed_pixels=2), dict(rect(0, 0, 1, 1), changed_pixels=1)])
        for key, data in (("reference", expected), ("current", actual), ("diff", mask)):
            self.assertEqual(result[key + "_sha256"], hashlib.sha256(data).hexdigest())
            preview = result["previews"][key]
            raw = base64.b64decode(preview["body"], validate=True)
            self.assertEqual(preview["sha256"], hashlib.sha256(raw).hexdigest())
            decoded = png.parse(raw, viewport)
            first = next(decoded.rgba_rows()).cast("B")[:4]
            self.assertEqual(bytes(first), {"reference": b"\x00\x00\x00\xff",
                                           "current": b"\xff\x00\x00\xff",
                                           "diff": b"\xff\xff\xff\xff"}[key])

    def test_patch_limit_preserves_whole_bbox_and_total(self):
        pixels = [(16 * i, 0) for i in range(12)]
        reference, current, _ = make_views(192, 8, pixels)
        viewport = dict(width=192, height=8)
        result = png.ComparisonBudget().compare(png.parse(current, viewport), png.parse(reference, viewport))
        self.assertEqual(len(result["patches"]), visual.MAX_REGIONS)
        self.assertEqual(result["changed_pixels"], 12)
        self.assertEqual(result["bbox"], rect(0, 0, 177, 1))

    def test_noisy_pngs_shrink_together_and_one_changed_pixel_survives(self):
        width, height = 248, 147
        rng = random.Random(42)
        rgb = [bytearray(rng.randbytes(width * 3)) for _ in range(height)]
        viewport = dict(width=width, height=height)
        reference = png.parse(image(rgb, width, height), viewport)
        rgb[-1][-1] ^= 1
        current = png.parse(image(rgb, width, height), viewport)
        result = png.ComparisonBudget().compare(current, reference, with_previews=True)
        previews = result["previews"]
        shape = {k: previews["diff"][k] for k in ("width", "height")}
        self.assertLess(shape["width"], visual.PREVIEW_SIDE)
        for record in previews.values():
            self.assertEqual({k: record[k] for k in shape}, shape)
            self.assertLessEqual(len(base64.b64decode(record["body"])), visual.PREVIEW_BYTES)
        diff = png.parse(base64.b64decode(previews["diff"]["body"]), shape)
        self.assertEqual(bytes(list(diff.rgba_rows())[-1].cast("B")[-4:]), b"\xff" * 4)
        self.assertEqual(result["bbox"], rect(width-1, height-1, 1, 1))


class ReporterVisualTests(unittest.TestCase):
    def setUp(self):
        self.viewport = {"width": 24, "height": 12}
        reference, current, mask = make_views(24, 12, [(7, 4)])
        self.record = {"viewport": self.viewport, "changed_pixels": 1, "bbox": rect(7, 4, 1, 1),
                       "patches": [dict(rect(0, 0, 12, 10), changed_pixels=1)],
                       "elements": [{"label": "heading", "reference": rect(2, 2, 8, 2),
                                     "current": rect(3.5, 1, 9, 2)}],
                       "threshold": {"metric": "changed pixels", "maximum": 0, "observed": 1}}
        self.record["previews"] = {}
        for key, data in (("reference", reference), ("current", current), ("diff", mask)):
            self.record[key + "_sha256"] = hashlib.sha256(data).hexdigest()
            preview = image([b"\0" * 12] * 2, 4, 2)
            self.record["previews"][key] = {"width": 4, "height": 2, "body": base64.b64encode(preview).decode()}

    def test_checker_offsets_partial_tile_and_digest_are_bound_to_observation(self):
        result = validate(self.record)
        self.assertEqual(result["source"], "checker")
        self.assertEqual(result["patches"], self.record["patches"])
        self.assertEqual(result["threshold"], self.record["threshold"])
        self.assertEqual(result["elements"][0]["offset"], rect(1.5, -1, 1, 0))
        body = result["previews"]["reference"]["body"]
        self.assertEqual(result["previews"]["reference"]["sha256"], hashlib.sha256(base64.b64decode(body)).hexdigest())

    def test_reported_geometry_inconsistencies_cannot_be_used_as_guidance(self):
        options = [
            {"bbox": None}, {"bbox": rect(7, 4, 2, 12)}, {"bbox": rect(6, 4, 1, 1),
                                                              "patches": [dict(rect(7, 4, 1, 1), changed_pixels=1)]},
            {"bbox": rect(7, 4, True, 1)}, {"changed_pixels": 0}, {"changed_pixels": 4},
            {"current_sha256": self.record["reference_sha256"]}, {"diff_sha256": "unknown"},
            {"patches": []}, {"patches": self.record["patches"] * 2},
            {"patches": [dict(rect(0, 0, 25, 12), changed_pixels=1)]},
            {"threshold": {"metric": "difference", "observed": 0.2, "maximum": True}},
            {"elements": self.record["elements"] * 2}, {"elements": [{"label": "",
             "reference": rect(0, 0, 1, 1), "current": rect(0, 0, 1, 1)}]},
            {"threshold": {"metric": "difference", "observed": float("inf"), "maximum": 1}},
            {"viewport": {"width": 24.0, "height": 12}}, {"path": "/outside.png"},
        ]
        for change in options:
            with self.subTest(keys=list(change)), self.assertRaises(ValueError):
                validate({**self.record, **change})

    def test_thumbnail_must_be_inline_png_with_bounded_bytes_and_matching_dimensions(self):
        for patch in ({"body": "!"}, {"width": 5}, {"height": 0}, {"body": "A" * (17 * 1024)},
                      {"path": "/not-read"}, {"body": base64.b64encode(b"not PNG").decode()}):
            bad = copy.deepcopy(self.record)
            bad["previews"]["current"].update(patch)
            with self.subTest(fields=list(patch)), self.assertRaises(ValueError):
                validate(bad)
        size = sum(len(p["body"]) for p in self.record["previews"].values())
        budget = visual.PreviewBudget(size)
        self.assertIn("previews", validate(self.record, budget))
        second = validate(self.record, budget)
        self.assertNotIn("previews", second)
        self.assertEqual(second["preview_issue"], "PREVIEW_BUDGET")
        self.assertEqual(second["bbox"], self.record["bbox"])

    def test_cases_entrypoint_preserves_verdict_and_rejects_unbound_visuals(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            spec = {"format": "cases-json", "argv": [sys.executable, "-c", "print(open('report.json').read())"]}
            def check(rows):
                (root / "report.json").write_text(json.dumps({"cases": rows}))
                return run_checker(spec, ["view"], root)["cases"]["view"]
            row = {"id": "view", "status": "FAIL", "observed": "heading shifted", "visual": self.record}
            valid = check([row])
            self.assertEqual(valid["status"], "FAIL")
            self.assertIn("previews", valid["visual_evidence"])
            self.assertIn("stdout:sha256:", valid["evidence"])
            self.assertNotIn("previews", check([dict(row, status="PASS")])["visual_evidence"])
            for rows in ([dict(row, status="SKIP")], [], [row, row], [dict(row, observed="")]):
                self.assertNotIn("visual_evidence", check(rows))
            bad = check([dict(row, visual=dict(self.record, path="/not-read"))])
            self.assertEqual((bad["status"], bad["visual_evidence_issue"]), ("FAIL", "INVALID_VISUAL_EVIDENCE"))
            self.assertNotIn("visual_evidence", bad)
