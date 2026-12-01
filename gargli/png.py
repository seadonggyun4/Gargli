"""Decode the bounded 8-bit PNG subset accepted as browser evidence."""
from dataclasses import dataclass
import hashlib
import math
import struct
import zlib

from .visual import MAX_REGIONS, PREVIEW_BYTES, PREVIEW_SIDE, thumbnail


PIXEL_LIMIT = 16 * 1024 * 1024


@dataclass(frozen=True)
class Screenshot:
    sha256: str
    width: int
    height: int
    channels: int
    scanlines: bytes

    def rgba_rows(self):
        """Reconstruct samples per PNG section 9.2, padding RGB with opaque alpha."""
        row_bytes = self.width * self.channels
        previous = bytearray(row_bytes)
        for start in range(0, len(self.scanlines), row_bytes + 1):
            method = self.scanlines[start]
            row = bytearray(self.scanlines[start + 1:start + 1 + row_bytes])
            _unfilter(row, previous, self.channels, method)
            previous = row
            if self.channels == 4:
                yield memoryview(row).cast("I")
            else:
                rgba = bytearray(b"\xff") * (self.width * 4)
                for channel in range(3):
                    rgba[channel::4] = row[channel::3]
                yield memoryview(rgba).cast("I")


def _unfilter(row, previous, channels, method):
    if method == 1:  # Sub
        for i in range(channels, len(row)):
            row[i] = (row[i] + row[i - channels]) & 255
    elif method == 2:  # Up
        for i, above in enumerate(previous):
            row[i] = (row[i] + above) & 255
    elif method in (3, 4):  # Average, Paeth
        for i in range(len(row)):
            left = row[i - channels] if i >= channels else 0
            above = previous[i]
            if method == 3:
                predictor = (left + above) // 2
            else:
                diagonal = previous[i - channels] if i >= channels else 0
                predictor = _paeth(left, above, diagonal)
            row[i] = (row[i] + predictor) & 255


def _paeth(left, above, diagonal):
    predicted = left + above - diagonal
    a, b, c = abs(predicted - left), abs(predicted - above), abs(predicted - diagonal)
    if a <= b and a <= c:
        return left
    return above if b <= c else diagonal


class ComparisonBudget:
    """Cap optional pixel comparisons per checker report (independent of acceptance)."""

    def __init__(self, limit=8 * 1024 * 1024):
        self.remaining = limit

    def compare(self, actual, reference, *, with_previews=False):
        """Compare decoded RGBA samples once. All rectangle coordinates are viewport pixels."""
        if (actual.width, actual.height) != (reference.width, reference.height):
            raise ValueError("Pixel comparisons require matching viewport dimensions.")
        size = actual.width * actual.height
        if size > self.remaining:
            return None
        self.remaining -= size
        return _comparison(actual, reference, with_previews)

    def difference_fraction(self, actual, reference):
        if (actual.width, actual.height) != (reference.width, reference.height):
            raise ValueError("Pixel comparisons require matching viewport dimensions.")
        if actual.sha256 == reference.sha256:
            return 0.0
        result = self.compare(actual, reference)
        if result is not None:
            return result["changed_pixels"] / (actual.width * actual.height)
        return None


def _encoded(rows, width, height, color):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(data, zlib.crc32(kind)))
    header = struct.pack(">IIBBBBB", width, height, 8, color, 0, 0, 0)
    data = zlib.compress(b"".join(b"\0" + row for row in rows))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", data) + chunk(b"IEND", b"")


def _box(left, top, right, bottom):
    return {"x": left, "y": top, "width": right - left, "height": bottom - top}


class _Thumbnails:
    """Nearest-neighbor color views and max-pooled diff to retain isolated changes."""

    def __init__(self, width, height):
        scale = min(1, PREVIEW_SIDE / max(width, height))
        self.width = max(1, round(width * scale))
        self.height = max(1, round(height * scale))
        self.src_height = height
        self.sample_y = {y * height // self.height for y in range(self.height)}
        self.sample_x = [x * width // self.width for x in range(self.width)] + [width]
        self.color = {"reference": [], "current": []}
        self.diff = [bytearray(self.width) for _ in range(self.height)]

    def observe(self, y, current, reference, mask):
        if y in self.sample_y:
            for label, row in (("current", current), ("reference", reference)):
                raw = row.cast("B")
                self.color[label].append(b"".join(raw[x * 4:x * 4 + 4] for x in self.sample_x[:-1]))
        if mask.count(255):
            dest = self.diff[min(self.height - 1, ((y + 1) * self.height - 1) // self.src_height)]
            for x, (start, end) in enumerate(zip(self.sample_x, self.sample_x[1:])):
                if not dest[x] and mask.find(255, start, end) >= 0:
                    dest[x] = 255

    def images(self):
        # Uncompressible RGBA noise may exceed the byte cap at full thumbnail size.
        # Reduce all three together, preserving one common viewport transform.
        width, height = self.width, self.height
        colors, diff = self.color, self.diff
        while True:
            result = {label: _encoded(rows, width, height, 6) for label, rows in colors.items()}
            diff_rgb = (bytes(v for px in row for v in (px, px, px)) for row in diff)
            result["diff"] = _encoded(diff_rgb, width, height, 2)
            if all(len(data) <= PREVIEW_BYTES for data in result.values()):
                return {role: thumbnail(data, width, height) for role, data in result.items()}
            w2, h2 = max(1, width // 2), max(1, height // 2)
            xs = [x * width // w2 for x in range(w2)] + [width]
            ys = [y * height // h2 for y in range(h2)] + [height]
            colors = {role: [b"".join(rows[y][4*x:4*x+4] for x in xs[:-1]) for y in ys[:-1]]
                      for role, rows in colors.items()}
            diff = [bytes(255 if any(row.find(255, x, x2) >= 0 for row in diff[y:y2]) else 0
                          for x, x2 in zip(xs, xs[1:])) for y, y2 in zip(ys, ys[1:])]
            width, height = w2, h2


def _comparison(actual, reference, with_previews):
    width, height = actual.width, actual.height
    tile_size = max(16, math.ceil(max(width, height) / 16))
    empty = bytes(width)
    masks = []
    tiles = {}
    thumbnails = _Thumbnails(width, height) if with_previews else None
    for y, (a, b) in enumerate(zip(actual.rgba_rows(), reference.rgba_rows(), strict=True)):
        mask = empty
        if a != b:
            mask = bytes(255 if x != ref else 0 for x, ref in zip(a, b, strict=True))
            for start in range(0, width, tile_size):
                end = min(start + tile_size, width)
                left = mask.find(255, start, end)
                if left < 0:
                    continue
                right = mask.rfind(255, left, end) + 1
                count = mask.count(255, left, right)
                region = tiles.setdefault((start, y // tile_size), [left, y, right, y + 1, 0])
                region[0] = min(left, region[0])
                region[2] = max(right, region[2])
                region[3] = y + 1
                region[4] += count
        masks.append(mask)
        if thumbnails:
            thumbnails.observe(y, a, b, mask)
    regions = sorted(tiles.values(), key=lambda r: (-r[4], r[1], r[0]))
    bbox = None
    if regions:
        bbox = _box(min(r[0] for r in regions), min(r[1] for r in regions),
                    max(r[2] for r in regions), max(r[3] for r in regions))
    result = {"source": "browser", "viewport": {"width": width, "height": height},
              "reference_sha256": reference.sha256, "current_sha256": actual.sha256,
              "diff_sha256": hashlib.sha256(_encoded(masks, width, height, 0)).hexdigest(),
              "changed_pixels": sum(r[4] for r in regions), "bbox": bbox,
              "patches": [dict(_box(*r[:4]), changed_pixels=r[4]) for r in regions[:MAX_REGIONS]]}
    if thumbnails:
        result["previews"] = thumbnails.images()
    return result


def parse(data, viewport):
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
    return Screenshot(hashlib.sha256(data).hexdigest(), w, h, 3 if color == 2 else 4, pixels)
