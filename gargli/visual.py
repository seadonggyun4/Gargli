"""Bounded, case-scoped visual observations from a trusted checker."""
import base64
import hashlib
import math
import re

from . import inputs


MAX_REGIONS = 8
PREVIEW_SIDE = 128
PREVIEW_BYTES = 12 * 1024
PREVIEW_ROLES = ("reference", "current", "diff")


def _integer(value, minimum, maximum):
    return type(value) is int and minimum <= value <= maximum


def _number(value):
    return type(value) in (int, float) and abs(value) <= 2**53 - 1 and math.isfinite(value)


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("Expected a SHA-256 digest.")
    return value


def _label(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 100 or not value.strip() or not value.isprintable():
        raise ValueError("Expected a bounded label.")
    return value


def _rect(value, viewport, *, integral=True):
    inputs.fields(value, ("x", "y", "width", "height"))
    for origin, extent in (("x", "width"), ("y", "height")):
        start, size = value[origin], value[extent]
        if (not _number(start) or not _number(size) or start < 0 or size <= 0
                or start + size > viewport[extent]
                or integral and (type(start) is not int or type(size) is not int)):
            raise ValueError("Rectangle lies outside its viewport or has invalid dimensions.")
    return value


def _end(rect, axis):
    return rect[axis] + rect["width" if axis == "x" else "height"]


def elements(rows, viewport):
    if not isinstance(rows, list) or len(rows) > MAX_REGIONS:
        raise ValueError("Too many element observations.")
    observed = []
    labels = set()
    for row in rows:
        inputs.fields(row, ("label", "reference", "current"))
        label = _label(row["label"])
        if label in labels:
            raise ValueError("Ambiguous element observation.")
        labels.add(label)
        reference = _rect(row["reference"], viewport, integral=False)
        current = _rect(row["current"], viewport, integral=False)
        observed.append({**row, "offset": {field: current[field] - reference[field] for field in reference}})
    return observed


def _patches(rows, bbox, changed, viewport):
    if not isinstance(rows, list) or len(rows) > MAX_REGIONS or bool(rows) != bool(changed):
        raise ValueError("Expected bounded patches for changed pixels.")
    patches = []
    total = 0
    for patch in rows:
        inputs.fields(patch, ("x", "y", "width", "height", "changed_pixels"))
        rect = {key: patch[key] for key in ("x", "y", "width", "height")}
        _rect(rect, viewport)
        # Checkers may report a fixed tile which includes unchanged pixels.
        # Only pixels in the exact global bbox can contribute to its count.
        overlap = {a: max(0, min(_end(rect, a), _end(bbox, a)) - max(rect[a], bbox[a]))
                   for a in ("x", "y")}
        if any(all(rect[a] < _end(prior, a) and prior[a] < _end(rect, a)
                   for a in ("x", "y")) for prior in patches):
            raise ValueError("Pixel patches overlap.")
        if not _integer(patch["changed_pixels"], 1, overlap["x"] * overlap["y"]):
            raise ValueError("Invalid patch pixel count.")
        total += patch["changed_pixels"]
        patches.append(patch)
    if total > changed:
        raise ValueError("Patch counts exceed changed pixel count.")
    if changed and total == changed and any(
        min(p[a] for p in patches) > bbox[a] or max(_end(p, a) for p in patches) < _end(bbox, a)
        for a in ("x", "y")
    ):
        raise ValueError("Bounding box disagrees with fully accounted patches.")
    return patches


class PreviewBudget:
    """Limit stored base64 bytes of whole image triplets across one submission."""

    def __init__(self, limit=128 * 1024):
        self.remaining = limit

    def attach(self, visual, previews):
        size = sum(len(part["body"]) for part in previews.values())
        if size > self.remaining:
            visual["preview_issue"] = "PREVIEW_BUDGET"
            return
        self.remaining -= size
        visual["previews"] = previews


def _previews(records, viewport):
    from .png import parse
    inputs.fields(records, PREVIEW_ROLES)
    validated = {}
    dimensions = None
    for role in PREVIEW_ROLES:
        record = records[role]
        inputs.fields(record, ("width", "height", "body"))
        w, h, body = record["width"], record["height"], record["body"]
        if (not _integer(w, 1, min(PREVIEW_SIDE, viewport["width"]))
                or not _integer(h, 1, min(PREVIEW_SIDE, viewport["height"]))
                or dimensions is not None and (w, h) != dimensions
                or abs(w * viewport["height"] - h * viewport["width"]) > max(viewport.values())):
            raise ValueError("Previews must share dimensions and depict the full viewport.")
        dimensions = (w, h)
        if not isinstance(body, str) or not 0 < len(body) <= 4 * ((PREVIEW_BYTES + 2) // 3):
            raise ValueError("Expected a bounded thumbnail.")
        data = base64.b64decode(body, validate=True)
        if not 0 < len(data) <= PREVIEW_BYTES:
            raise ValueError("Thumbnail exceeds byte limit.")
        image = parse(data, {"width": w, "height": h})
        validated[role] = {**record, "sha256": image.sha256}
    return validated


def reported(value, budget, *, with_previews):
    """Validate geometry, then bind thumbnail bytes to their own SHA-256 digests.

    The configured checker attests to its full-resolution images and measures.
    Its stdout receipt identifies the report. No locator in it is dereferenced.
    """
    inputs.fields(value, ("viewport", "reference_sha256", "current_sha256", "diff_sha256",
                          "changed_pixels", "bbox", "patches"), ("elements", "previews", "threshold"))
    viewport = value["viewport"]
    inputs.fields(viewport, ("width", "height"))
    if not all(_integer(n, 1, inputs.MAX_VIEWPORT) for n in viewport.values()):
        raise ValueError("Invalid visual viewport.")
    visual = {"source": "checker", "viewport": viewport}
    for field in ("reference_sha256", "current_sha256", "diff_sha256"):
        visual[field] = _digest(value[field])
    changed = value["changed_pixels"]
    if not _integer(changed, 0, viewport["width"] * viewport["height"]):
        raise ValueError("Invalid number of changed pixels.")
    bbox = None
    if changed:
        bbox = _rect(value["bbox"], viewport)
        if changed > bbox["width"] * bbox["height"] or visual["reference_sha256"] == visual["current_sha256"]:
            raise ValueError("Changed pixels disagree with reported images or bounds.")
    elif value["bbox"] is not None:
        raise ValueError("Empty diff must have a null bounding box.")
    visual.update(changed_pixels=changed, bbox=bbox, patches=_patches(value["patches"], bbox, changed, viewport))
    if "threshold" in value:
        threshold = value["threshold"]
        inputs.fields(threshold, ("metric", "observed", "maximum"))
        _label(threshold["metric"])
        if any(not _number(threshold[k]) or threshold[k] < 0 for k in ("observed", "maximum")):
            raise ValueError("Invalid reported threshold.")
        visual["threshold"] = threshold
    if "elements" in value:
        visual["elements"] = elements(value["elements"], viewport)
    if "previews" in value and with_previews:
        budget.attach(visual, _previews(value["previews"], viewport))
    return visual


def thumbnail(data, width, height):
    return {"width": width, "height": height, "body": base64.b64encode(data).decode("ascii"),
            "sha256": hashlib.sha256(data).hexdigest()}
