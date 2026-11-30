"""Bind inline Playwright evidence to one registered browser case."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import zlib

from . import inputs


PNG_LIMIT = 2 * 1024 * 1024
PIXEL_LIMIT = 16 * 1024 * 1024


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


def _input_digest(root, name, cache, viewport=None):
    # One invocation can inspect the same document at many screens or states.
    key = (name, (viewport["width"], viewport["height"]) if viewport else None)
    if key in cache:
        return cache[key]
    relative = Path(name)
    if relative.is_absolute() or not relative.parts or any(
            part in {"..", ".git", ".gargli", ".golem"} for part in relative.parts):
        raise ValueError("Expected a relative browser input inside the project.")
    path = root.resolve()
    for part in relative.parts:
        path /= part
        if path.is_symlink():
            raise ValueError("Browser inputs cannot use symlinks.")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Expected a regular browser input file.")
        if viewport:
            data = src.read(PNG_LIMIT + 1)
            if len(data) > PNG_LIMIT:
                raise ValueError("Reference PNG exceeds 2 MiB.")
            value = _png_digest(data, viewport)
        else:
            value = hashlib.file_digest(src, "sha256").hexdigest()
    cache[key] = value
    return value


def _png_digest(data, viewport):
    """Check the bounded RGB/RGBA PNG subset produced by viewport screenshots."""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Expected a PNG screenshot.")
    cursor = 8
    stride = 0
    compressed = bytearray()
    saw_data = False
    metadata = set()
    chunks = 0
    while len(data) - cursor >= 12:
        chunks += 1
        if chunks > 4096:
            raise ValueError("Screenshot PNG has too many chunks.")
        length, kind = struct.unpack_from(">I4s", data, cursor)
        end = cursor + 8 + length
        if end + 4 > len(data):
            raise ValueError("Truncated PNG chunk.")
        payload = memoryview(data)[cursor + 8:end]
        crc = struct.unpack_from(">I", data, end)[0]
        if zlib.crc32(payload, zlib.crc32(kind)) != crc:
            raise ValueError("Invalid PNG chunk checksum.")
        cursor = end + 4
        if not stride:
            if kind != b"IHDR" or length != 13:
                raise ValueError("Missing PNG header.")
            w, h, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", payload)
            if ((w, h) != (viewport["width"], viewport["height"]) or w * h > PIXEL_LIMIT
                    or not w or not h or depth != 8 or color not in (2, 6)
                    or compression or filtering or interlace):
                raise ValueError("Expected an 8-bit RGB/RGBA PNG matching the CSS viewport.")
            stride = 1 + w * (3 if color == 2 else 4)
        elif kind == b"IDAT":
            saw_data = True
            compressed.extend(payload)
        elif kind == b"IEND" and not length and saw_data and cursor == len(data):
            break
        else:
            srgb = kind == b"sRGB" and length == 1 and payload[0] <= 3
            pixel_density = kind == b"pHYs" and length == 9 and payload[-1] <= 1
            if saw_data or kind in metadata or not (srgb or pixel_density):
                raise ValueError("Unsupported or misplaced PNG chunk.")
            metadata.add(kind)
    else:
        raise ValueError("Incomplete screenshot PNG.")
    expected_bytes = viewport["height"] * stride
    decoder = zlib.decompressobj()
    pixels = decoder.decompress(compressed, expected_bytes + 1)
    if (len(pixels) != expected_bytes or not decoder.eof or decoder.unused_data
            or any(value > 4 for value in pixels[::stride])):
        raise ValueError("Invalid PNG scanlines.")
    return hashlib.sha256(data).hexdigest()


def _context_text(value):
    viewport = value["viewport"]
    return (f"{value['screen'][:120]!r} / {value['state'][:120]!r} "
            f"at {viewport['width']}x{viewport['height']}")


def browser_result(test, check, root, outcome, input_cache, browser_hashes):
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
            expected_target = _input_digest(root, check["target"], input_cache)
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
            evidence["screenshot_sha256"] = _png_digest(screenshot, viewport)
            evidence["reference_sha256"] = _input_digest(root, check["reference"], input_cache, viewport)
            if pinned is not None and evidence["reference_sha256"] != pinned:
                return ("UNVERIFIED", "VISUAL_REFERENCE_CHANGED",
                        f"Reference PNG SHA-256 {evidence['reference_sha256']} differs "
                        f"from the registered digest {pinned}.", evidence)
            if status == "PASS" and evidence["screenshot_sha256"] != evidence["reference_sha256"]:
                return ("FAIL", "VISUAL_MISMATCH",
                        "Encoded viewport PNG differs from the registered reference. "
                        f"Observed {evidence['screenshot_sha256']}, expected {evidence['reference_sha256']}.",
                        evidence)
    except (ValueError, OSError, TypeError, KeyError, RecursionError, zlib.error) as exc:
        detail = str(exc)[:512].encode("utf-8", "backslashreplace").decode("utf-8")
        return "UNVERIFIED", "INVALID_BROWSER_EVIDENCE", detail, evidence or None
    return status, code, observed, evidence
