"""Bounded detail images from an operator's exact, scored screenshot pair."""
import hashlib
from itertools import islice
import math
import zlib

from . import png, visual


def _parse(data, digest, size):
    w, h = size["width"], size["height"]
    if (type(w) != int or type(h) != int or not 1 <= w <= 8192 or not 1 <= h <= 8192
            or w * h > 4 * 1024 * 1024 or not 0 < len(data) <= 8 * 1024 * 1024
            or hashlib.sha256(data).hexdigest() != digest):
        raise ValueError("Screenshot differs from its scored bytes or exceeds the observation budget")
    return png.parse(data, size)


def _crop(image, x, y, w, h):
    return [row.cast("B")[4*x:4*(x+w)].tobytes()
            for row in islice(image.rgba_rows(), y, y+h)]


def _center(ev, width, height, axis):
    if axis == "controls":
        for example in ev["repair_axes"]["controls"].get("examples", []):
            for side in ("current", "reference"):
                box = (example.get(side) or {}).get("bounds") or {}
                coords = [box.get(k) for k in ("x", "y", "width", "height")]
                if not all(type(v) in (int, float) and math.isfinite(v) for v in coords):
                    continue
                x, y, w, h = coords
                if w > 0 and h > 0 and 0 <= x + w / 2 < width and 0 <= y + h / 2 < height:
                    return int(x + w / 2), int(y + h / 2)
        return None
    if ev.get("patches"):
        patch = ev["patches"][0]
        x, y = patch["x"] + patch["width"] // 2, patch["y"] + patch["height"] // 2
        if 0 <= x < width and 0 <= y < height:
            return x, y
    return None


def native_detail(reference_bytes, current_bytes, row, *, axis=None):
    """Return at most one native-resolution triplet. An absent crop cannot change QA."""
    ev = row.get("visual_evidence", {})
    if (row.get("checker") != "gargli-design" or row.get("code") != "DESIGN_MISMATCH"
            or row.get("status") != "FAIL"
            or ev.get("coordinate_space") != "retained region CSS pixels"):
        return None
    try:
        width, height = ev["viewport"]["width"], ev["viewport"]["height"]
        center = _center(ev, width, height, axis)
        if center is None:
            return None
        px, py = center
        images = [_parse(data, ev[role + "_sha256"], ev["repair_axes"]["pixels"][role + "_size"])
                  for role, data in (("reference", reference_bytes), ("current", current_bytes))]
        if (width, height) != (min(img.width for img in images), min(img.height for img in images)):
            return None
        # Preserve one source pixel per output pixel even for high entropy images.
        # Reduce the actual crop bounds if the encoded PNG exceeds the wire limit.
        for side in (visual.PREVIEW_SIDE, visual.PREVIEW_SIDE // 2, visual.PREVIEW_SIDE // 4):
            w, h = min(width, side), min(height, side)
            x = max(0, min(px - w // 2, width - w))
            y = max(0, min(py - h // 2, height - h))
            ref, cur = [_crop(image, x, y, w, h) for image in images]
            mask = [bytes(255 if a != b else 0 for a, b in zip(memoryview(before).cast('I'),
                                                                  memoryview(after).cast('I'), strict=True))
                    for before, after in zip(ref, cur, strict=True)]
            # The preview transport accepts RGB/RGBA PNGs. Encode the binary
            # disagreement mask as RGB while preserving each output pixel.
            rgb = [b"".join(bytes((v, v, v)) for v in line) for line in mask]
            data = {"reference": png._encoded(ref, w, h, 6), "current": png._encoded(cur, w, h, 6),
                    "diff": png._encoded(rgb, w, h, 2)}
            if max(map(len, data.values())) <= visual.PREVIEW_BYTES:
                return ({"scope": "native_resolution_crop", "coordinates": ev["coordinate_space"],
                         "focus": "control_example" if axis == "controls" else "pixel_patch",
                         "crop": {"x": x, "y": y, "width": w, "height": h},
                         "reference_sha256": ev["reference_sha256"], "current_sha256": ev["current_sha256"]},
                        {k: visual.thumbnail(v, w, h) for k, v in data.items()})
    except (KeyError, TypeError, ValueError, OSError, zlib.error):
        return None
