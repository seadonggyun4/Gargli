"""Exact measurements on supplied bytes, independent of tab provenance or grading."""
import base64
import struct
import unittest
from unittest.mock import patch

from gargli import in_app_pixels, png


def b64(rows, channels=6):
    width = len(rows[0]) // (4 if channels == 6 else 3)
    return base64.b64encode(png._encoded(rows, width, len(rows), channels)).decode("ascii")


class InAppPixelsTest(unittest.TestCase):
    def compare(self, a, b):
        return in_app_pixels.measure({"reference_png": a, "target_png": b})

    def test_zero_and_one_pixel_include_alpha_and_keep_location(self):
        reference = b64([b"\x12\x34\x56\xff" * 2])
        equal_rgb = b64([b"\x12\x34\x56" * 2], 2)
        same = self.compare(reference, equal_rgb)
        self.assertNotEqual(same["reference_sha256"], same["target_sha256"])
        self.assertEqual(same["changed_pixels"], 0)
        changed = self.compare(reference, b64([bytes.fromhex("123456ff123456fe")]))
        self.assertEqual(changed["changed_pixels"], 1)
        self.assertEqual(changed["total_pixels"], 2)
        self.assertEqual(changed["difference_bounds"], {"x": 1, "y": 0, "width": 1, "height": 1})
        self.assertNotIn("status", changed)

    def test_mismatched_dimension_bad_crc_and_excessive_image_are_not_scored(self):
        small = b64([bytes(4)])
        invalid = bytearray(base64.b64decode(small))
        invalid[-1] ^= 1
        huge = bytearray(base64.b64decode(small))
        huge[16:24] = struct.pack(">II", 8192, 8192)
        for value in ("!", b64([bytes(8)]), base64.b64encode(invalid).decode(),
                      base64.b64encode(huge).decode()):
            with self.subTest(length=len(value)), self.assertRaises(ValueError):
                self.compare(small, value)
        with patch.object(in_app_pixels, "MAX_ENCODED", 8), self.assertRaises(ValueError):
            self.compare(small, small)
