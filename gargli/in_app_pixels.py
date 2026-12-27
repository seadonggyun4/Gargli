"""Measure a pair of client-supplied PNGs without certifying how they were captured."""
import base64
import binascii
import struct

from . import inputs, png


# Two encoded images and the rest of the request must fit the existing 2 MiB MCP frame.
MAX_ENCODED = 900_000
MAX_PIXELS = 2_500_000


def _read_png(text):
    if not isinstance(text, str) or not 1 <= len(text) <= MAX_ENCODED:
        raise ValueError("Expected a bounded base64 PNG.")
    try:
        data = base64.b64decode(text, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("Invalid base64 PNG.") from exc
    if len(data) < 33 or data[:16] != b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR":
        raise ValueError("Expected a PNG with an IHDR header.")
    width, height = struct.unpack_from(">II", data, 16)
    if not 0 < width * height <= MAX_PIXELS or max(width, height) > inputs.MAX_VIEWPORT:
        raise ValueError("Screenshot dimensions exceed the in-app observation limit.")
    return png.parse(data, {"width": width, "height": height})


def measure(pair):
    inputs.fields(pair, ("reference_png", "target_png"))
    reference = _read_png(pair["reference_png"])
    target = _read_png(pair["target_png"])
    diff = png.ComparisonBudget(MAX_PIXELS).compare(target, reference)
    return {
        "source": "CLIENT_SUPPLIED_PNG_PAIR", "width": target.width, "height": target.height,
        "reference_sha256": reference.sha256, "target_sha256": target.sha256,
        "changed_pixels": diff["changed_pixels"], "difference_bounds": diff["bbox"],
        "total_pixels": target.width * target.height,
    }
