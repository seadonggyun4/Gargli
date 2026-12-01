"""Bind inline Playwright evidence to one registered browser case."""
import base64
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import zlib

from . import inputs, png, visual


PNG_LIMIT = 2 * 1024 * 1024
PIXEL_METRIC = {"direction": "minimize", "min_delta": 0.001}


def _attachment(rows, name, mime, limit):
    matches = [entry for entry in rows if entry.get("name") == name]
    if len(matches) != 1:
        raise ValueError(f"Expected one {name} attachment, found {len(matches)}.")
    entry = matches[0]
    body = entry.get("body")
    if (entry.get("contentType") != mime or "path" in entry
            or not isinstance(body, str) or len(body) > 4 * ((limit + 2) // 3)):
        raise ValueError(f"Expected bounded inline {mime} bytes in {name}.")
    content = base64.b64decode(body, validate=True)
    if not 0 < len(content) <= limit:
        raise ValueError(f"Invalid attachment size for {name}.")
    return content


def _open_input(root, name):
    relative = Path(name)
    if relative.is_absolute() or not relative.parts or any(
            part in {"..", ".git", ".gargli", ".golem"} for part in relative.parts):
        raise ValueError("Expected a relative browser input inside the project.")
    with ExitStack() as stack:
        parent = stack.enter_context(inputs._directory(root))
        for part in relative.parts[:-1]:
            parent = stack.enter_context(inputs._directory(part, parent))
        fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError("Expected a regular browser input file.")
    return os.fdopen(fd, "rb")


def _target_digest(root, name, cache):
    if name not in cache:
        with _open_input(root, name) as src:
            cache[name] = hashlib.file_digest(src, "sha256").hexdigest()
    return cache[name]


def _reference_png(root, name, viewport):
    with _open_input(root, name) as src:
        data = src.read(PNG_LIMIT + 1)
    if len(data) > PNG_LIMIT:
        raise ValueError("Reference PNG exceeds 2 MiB.")
    return png.parse(data, viewport)


def _context_text(value):
    viewport = value["viewport"]
    return (f"{value['screen'][:120]!r} / {value['state'][:120]!r} "
            f"at {viewport['width']}x{viewport['height']}")


def _element_observations(attachments, evidence):
    """Optional checker-measured DOM bounds, explicitly bound to both images."""
    if not any(entry.get("name") == "gargli-elements" for entry in attachments):
        return
    try:
        raw = _attachment(attachments, "gargli-elements", "application/json", 16 * 1024)
        report = json.loads(raw.decode("utf-8"), object_pairs_hook=inputs._unique,
                            parse_constant=inputs.invalid_constant)
        inputs.fields(report, ("viewport", "reference_sha256", "current_sha256", "elements"))
        if inputs.digest(report["viewport"]) != inputs.digest(evidence["viewport"]) or any(
                report[key] != evidence[key] for key in ("reference_sha256", "current_sha256")):
            raise ValueError("Element observation does not match both screenshots.")
        evidence["elements"] = visual.elements(report["elements"], evidence["viewport"])
        evidence["element_source"] = "checker"
    except (ValueError, TypeError, RecursionError):
        evidence["elements_issue"] = "INVALID_ELEMENT_OBSERVATION"


def browser_result(test, check, root, outcome, input_cache, browser_hashes, pixel_budget, preview_budget):
    """Return the normalized assertion and its bounded, verified observation."""
    status, code, observed = outcome
    if status == "UNVERIFIED":
        return status, code, observed, None
    if not check:
        return "UNVERIFIED", "MISSING_BROWSER_CONTRACT", "No registered browser observation.", None
    evidence = {}
    try:
        attachments = test["results"][0].get("attachments", [])
        if not isinstance(attachments, list) or not all(isinstance(row, dict) for row in attachments):
            raise ValueError("Malformed Playwright attachments.")
        raw = _attachment(attachments, "gargli-browser", "application/json", 16 * 1024)
        actual = json.loads(raw.decode("utf-8"), object_pairs_hook=inputs._unique,
                            parse_constant=inputs.invalid_constant)
        inputs.fields(actual, ("screen", "state", "viewport", "target_sha256"))
        viewport = actual["viewport"]
        inputs.fields(viewport, ("width", "height"))
        for key in ("screen", "state"):
            inputs.word(actual[key]).encode("utf-8", "strict")
        if any(type(n) is not int or not 1 <= n <= inputs.MAX_VIEWPORT for n in viewport.values()):
            raise ValueError("Invalid observed viewport dimensions.")
        if not isinstance(actual["target_sha256"], str) or not re.fullmatch("[0-9a-f]{64}", actual["target_sha256"]):
            raise ValueError("Invalid observed document SHA-256.")
        if any(actual[key] != check[key] for key in ("screen", "state", "viewport")):
            return ("UNVERIFIED", "BROWSER_CONTEXT_MISMATCH",
                    f"Observed {_context_text(actual)}; expected {_context_text(check)}.", None)
        if browser_hashes is None:
            expected_target = _target_digest(root, check["target"], input_cache)
        else:
            expected_target = browser_hashes.get(check["target"])
            if expected_target is None:
                return ("UNVERIFIED", "BROWSER_TARGET_UNAVAILABLE",
                        "Submitted inventory has no digest for the browser target.", None)
        if actual["target_sha256"] != expected_target:
            return ("UNVERIFIED", "BROWSER_TARGET_MISMATCH",
                    f"Observed document SHA-256 {actual['target_sha256']}, expected {expected_target}.", None)
        evidence = {**actual, "receipt_sha256": hashlib.sha256(raw).hexdigest()}
        if "reference" in check:
            pinned = browser_hashes.get(check["reference"]) if browser_hashes is not None else None
            if browser_hashes is not None and pinned is None:
                return ("UNVERIFIED", "VISUAL_REFERENCE_UNAVAILABLE",
                        "Registered inventory has no digest for the reference PNG.", evidence)
            screenshot = _attachment(attachments, "gargli-screenshot", "image/png", PNG_LIMIT)
            captured = png.parse(screenshot, viewport)
            reference = _reference_png(root, check["reference"], viewport)
            evidence["screenshot_sha256"] = captured.sha256
            evidence["reference_sha256"] = reference.sha256
            if pinned is not None and evidence["reference_sha256"] != pinned:
                return ("UNVERIFIED", "VISUAL_REFERENCE_CHANGED",
                        f"Reference PNG SHA-256 {evidence['reference_sha256']} differs "
                        f"from the registered digest {pinned}.", evidence)
            if captured.sha256 == reference.sha256:
                evidence["pixel_difference_fraction"] = 0.0
            else:
                geometry = pixel_budget.compare(captured, reference, with_previews=preview_budget.remaining > 0)
                if geometry is None:
                    evidence["progress_metrics_issue"] = "PIXEL_COMPARISON_BUDGET"
                else:
                    previews = geometry.pop("previews", None)
                    if previews:
                        preview_budget.attach(geometry, previews)
                    else:
                        geometry["preview_issue"] = "PREVIEW_BUDGET"
                    _element_observations(attachments, geometry)
                    evidence["visual_evidence"] = geometry
                    evidence["pixel_difference_fraction"] = geometry["changed_pixels"] / (captured.width * captured.height)
            if status == "PASS" and evidence["screenshot_sha256"] != evidence["reference_sha256"]:
                return ("FAIL", "VISUAL_MISMATCH",
                        "Encoded viewport PNG differs from the registered reference. "
                        f"Observed {evidence['screenshot_sha256']}, expected {evidence['reference_sha256']}.",
                        evidence)
    except (ValueError, OSError, TypeError, KeyError, RecursionError, zlib.error) as exc:
        detail = str(exc)[:512].encode("utf-8", "backslashreplace").decode("utf-8")
        return "UNVERIFIED", "INVALID_BROWSER_EVIDENCE", detail, evidence or None
    return status, code, observed, evidence
