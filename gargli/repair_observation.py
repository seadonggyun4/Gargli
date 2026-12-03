"""Optional feedback for one native visual failure, bound to both scored PNGs."""
from collections import Counter
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import stat
import sys
import tempfile

if __name__ == "__main__":
    # Isolated worker (-I); neither the target checkout nor its modules are on sys.path.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gargli import adapters, design_browser, design_controls, inputs, repair_crops, visual


_LIMIT = 96 * 1024
_SLOT = "latest-native-detail.json"
_FORMAT = "gargli-native-repair-1"
_TAGS = {"button", "input", "select", "textarea", "a", "summary"}
_PROBE = """root => {
  const visible = n => n.checkVisibility({checkVisibilityCSS:true,checkOpacity:true}) && n.getClientRects().length;
  const main = root.getBoundingClientRect(), tables = [];
  if (root.getElementsByTagName('*').length > 20000) return [];
  const candidates = root.matches('table') ? [root,...root.querySelectorAll('table')] : root.querySelectorAll('table');
  for (const table of candidates) {
    if (!visible(table)) continue;
    if (tables.length >= 4 || table.rows.length > 512) break;
    const rows = Array.from(table.rows).filter(visible);
    const selected = new Set([0,1, Math.floor(rows.length/2),rows.length-1]);
    const box=table.getBoundingClientRect(), samples=[];
    for (const index of [...selected].sort((a,b)=>a-b)) {
      if (index < 0 || index >= rows.length) continue;
      const row=rows[index], p=row.getBoundingClientRect(), widgets=[];
      for (const e of row.querySelectorAll('input,select,button,a[href],textarea,summary')) {
        if (!visible(e)) continue;
        const s=getComputedStyle(e), q=e.getBoundingClientRect();
        const margin=k=>Number.isFinite(parseFloat(s[k])) ? parseFloat(s[k]) : null;
        widgets.push({tag:e.localName, top:q.top-p.top, height:q.height,
                      margin_block_start:margin('marginBlockStart'),margin_block_end:margin('marginBlockEnd')});
        if(widgets.length===2) break;
      }
      samples.push({row:index+1,top:p.top-main.top,height:p.height,widgets});
    }
    tables.push({rows:rows.length,top:box.top-main.top,height:box.height,samples});
  }
  return tables;
}"""


@contextmanager
def _slot(directory, create=False):
    directory = Path(directory)
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ValueError("Expected a private operator evidence directory")
        yield fd
    finally:
        os.close(fd)


def _load(fd):
    n = os.open(_SLOT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(n, "rb") as f:
        st = os.fstat(f.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077
                or st.st_nlink != 1 or not 0 < st.st_size <= _LIMIT):
            raise ValueError("Unexpected repair evidence slot")
        data = f.read(_LIMIT + 1)
    record = json.loads(data) if len(data) == st.st_size else {}
    if not isinstance(record, dict) or record.get("format") != _FORMAT:
        raise ValueError("Unrecognized repair evidence slot")
    return record


def _binding(row):
    if (row.get("checker"), row.get("code"), row.get("status")) != ("gargli-design", "DESIGN_MISMATCH", "FAIL"):
        raise ValueError("Expected a failed local design observation")
    case = row["case"]
    if not isinstance(case, str) or row["id"] != "design:" + case:
        raise ValueError("Design case identifier mismatch")
    ev = row["visual_evidence"]
    return [row["id"], visual._digest(ev["reference_sha256"]), visual._digest(ev["current_sha256"])]


def _finite(x):
    return type(x) in (int, float) and math.isfinite(x) and abs(x) <= 32768


def _side(side):
    inputs.fields(side, ("controls", "tables"))
    counts, tables = side["controls"], side["tables"]
    if (not isinstance(counts, dict) or not counts.keys() <= design_controls._PUBLIC_ROLES | {"other"}
            or any(type(n) is not int or n <= 0 for n in counts.values()) or sum(counts.values()) > 512
            or not isinstance(tables, list) or len(tables) > 4):
        raise ValueError("Unbounded repair geometry")
    for t in tables:
        inputs.fields(t, ("rows", "top", "height", "samples"))
        if (type(t["rows"]) is not int or not 0 <= t["rows"] <= 512
                or not _finite(t["top"]) or not _finite(t["height"])
                or not isinstance(t["samples"], list) or len(t["samples"]) > 4):
            raise ValueError("Invalid table bounds")
        for s in t["samples"]:
            inputs.fields(s, ("row", "top", "height", "widgets"))
            if (type(s["row"]) is not int or not 1 <= s["row"] <= t["rows"]
                    or not all(_finite(s[k]) for k in ("top", "height"))
                    or not isinstance(s["widgets"], list) or len(s["widgets"]) > 2):
                raise ValueError("Invalid row sample")
            for w in s["widgets"]:
                inputs.fields(w, ("tag", "top", "height", "margin_block_start", "margin_block_end"))
                if (w["tag"] not in _TAGS or not all(_finite(w[k]) for k in ("top", "height"))
                        or any(w[k] is not None and not _finite(w[k]) for k in ("margin_block_start", "margin_block_end"))):
                    raise ValueError("Invalid row control measurement")


def _validate(record, row, snapshot):
    binding = _binding(row)
    if record.get("binding") != binding or record.get("snapshot") != visual._digest(snapshot):
        return None
    geometry = record["geometry"]
    inputs.fields(geometry, ("reference", "current"))
    for side in geometry.values():
        _side(side)
    out = {"geometry": geometry}
    detail = record.get("native_detail")
    if detail is not None:
        context, packet = detail
        inputs.fields(context, ("scope", "coordinates", "crop", "reference_sha256", "current_sha256"), ("focus",))
        crop = context["crop"]
        inputs.fields(crop, ("x", "y", "width", "height"))
        size = row["visual_evidence"]["viewport"]
        if (context["scope"] != "native_resolution_crop" or context["coordinates"] != "retained region CSS pixels"
                or context.get("focus", "pixel_patch") not in {"control_example", "pixel_patch"}
                or [context["reference_sha256"], context["current_sha256"]] != binding[1:]
                or not all(type(v) is int for v in crop.values())
                or not 0 <= crop["x"] <= size["width"]-crop["width"]
                or not 0 <= crop["y"] <= size["height"]-crop["height"]
                or not 1 <= crop["width"] <= visual.PREVIEW_SIDE or not 1 <= crop["height"] <= visual.PREVIEW_SIDE):
            raise ValueError("Invalid crop coordinates")
        inputs.fields(packet, visual.PREVIEW_ROLES)
        for image in packet.values():
            inputs.fields(image, ("width", "height", "body", "sha256"))
            if (image["width"], image["height"]) != (crop["width"], crop["height"]):
                raise ValueError("Repair crop dimensions changed")
        clean = {role: {k: v for k,v in img.items() if k != "sha256"} for role,img in packet.items()}
        verified = visual._previews(clean, {"width": crop["width"], "height": crop["height"]})
        if any(verified[k]["sha256"] != packet[k]["sha256"] for k in verified):
            raise ValueError("Repair crop changed")
        out["native_detail"] = [context, verified]
    return out


def read_observation(directory, row, *, snapshot):
    try:
        with _slot(directory) as fd:
            return _validate(_load(fd), row, snapshot)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None


def _publish(directory, record, row, snapshot):
    if _validate(record, row, snapshot) is None:
        return None
    payload = json.dumps(record, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode()
    if len(payload) > _LIMIT:
        return None
    with _slot(directory, create=True) as fd:
        try:
            _load(fd)  # Never replace an unrelated file at the reserved name.
        except FileNotFoundError:
            pass
        tmp = ".repair-" + secrets.token_hex(12)
        n = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            with os.fdopen(n, "wb") as f:
                f.write(payload)
            os.replace(tmp, _SLOT, src_dir_fd=fd, dst_dir_fd=fd)
        finally:
            try:
                os.unlink(tmp, dir_fd=fd)
            except FileNotFoundError:
                pass
    return read_observation(directory, row, snapshot=snapshot)


def replay(root, config, frozen, item, *, snapshot, destination, axis=None):
    """Cache one operator-selected failure only when staged inputs and both frames match."""
    try:
        binding = _binding(item)
        case = next(c for c in frozen["design_cases"] if c["id"] == item["case"])
        baseline = config["baseline"]
        targets = config["target"]
        with tempfile.TemporaryDirectory(prefix="gargli-repair-observation-") as tmp:
            work = Path(tmp)/"project"
            work.mkdir()
            inputs.inventory(root, baseline + targets, copy_to=work)
            if (inputs.inventory(work, baseline) != frozen["criteria"]["baseline"]
                    or inputs.inventory(work, targets) != snapshot):
                return None
            packet = Path(tmp)/"input.json"
            packet.write_text(json.dumps({"case": case, "row": item, "baseline": baseline, "target": targets, "axis": axis,
                    "routes": [[c["reference"], c["target"]] for c in frozen["design_cases"]]}, allow_nan=False))
            buffers = {"stdout": bytearray(), "stderr": bytearray()}
            code, reason = adapters._execute({"argv": [sys.executable, "-I", str(Path(__file__).resolve()), str(packet)],
                    "timeout_seconds": 35}, work, buffers, browser_cache=os.environ.get("PLAYWRIGHT_BROWSERS_PATH"))
            if code != 0 or reason != "EXITED" or len(buffers["stdout"]) > _LIMIT:
                return None
            record = json.loads(buffers["stdout"])
            if record.get("binding") != binding or record.get("format") != _FORMAT:
                return None
            record["snapshot"] = snapshot
            return _publish(destination, record, item, snapshot)
    except (StopIteration, OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None


class _RetainedContext:
    """Let the scorer close its view after the exact-frame diagnostic sampling finishes."""
    def __init__(self, context):
        self._context = context

    def __getattr__(self, name):
        return getattr(self._context, name)

    def close(self):
        pass  # The outer diagnostic owns and closes the isolated context.


class _ScopedBrowser:
    def __init__(self, browser):
        self.browser = browser
        self.context = None

    def new_context(self, **options):
        self.context = self.browser.new_context(**options)
        return _RetainedContext(self.context)


def _render(browser, packet, side, expected):
    case = packet["case"]
    owner = _ScopedBrowser(browser)
    excluded = case.get("excluded_regions", [])
    try:
        frame = design_browser._observe(owner, Path.cwd(), case, side, packet["baseline" if side=="reference" else "target"],
                            excluded, route_pairs=packet["routes"], expected_content=side=="target")
        if frame.pixels.sha256 != expected:
            raise ValueError("Observed frame differs from the scored receipt")
        page, = owner.context.pages
        key = side + "_selector"
        region = design_browser._scope_locator(page, case[key]).filter(visible=True).first
        tables = region.evaluate(_PROBE)
        # Only publish a measurement when the same region before and after sampling
        # produces exactly the native bytes scored for this side.
        css = "\n".join(":is(" + ex[key] + ") {display:none!important}" for ex in excluded if ex.get(key))
        options = dict(animations="disabled", caret="hide", scale="css", style=css or None)
        full = region.evaluate("e => e === document.body || e === document.documentElement")
        raw = page.screenshot(full_page=True, **options) if full else region.screenshot(**options)
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("Region changed during diagnostic sampling")
        roles = Counter(c["role"] if c["role"] in design_controls._PUBLIC_ROLES else "other" for c in frame.controls)
        geometry = {"controls": dict(roles), "tables": tables}
        _side(geometry)
        return raw, geometry
    finally:
        if owner.context is not None:
            owner.context.close()


def _worker(packet):
    row = packet["row"]
    binding = _binding(row)
    with design_browser.browser_session() as browser:
        ref, a = _render(browser, packet, "reference", binding[1])
        cur, b = _render(browser, packet, "target", binding[2])
    return {"format": _FORMAT, "binding": binding, "geometry": {"reference": a, "current": b},
            "native_detail": repair_crops.native_detail(ref, cur, row, axis=packet.get("axis"))}


if __name__ == "__main__":
    print(json.dumps(_worker(json.loads(Path(sys.argv[1]).read_bytes())), allow_nan=False))
