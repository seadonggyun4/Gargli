"""Local, invocation-bound observations for multi-state design requirements.

The operator's reviewed adapter selects the actual loopback service, verifies
its source/build, and drives its state. Core owns the state inventory, the
capture scope, the verdict and the link to this submission. Raw evidence is
private and ephemeral; the history contains IDs, measurements and digests.
"""
import base64
from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import struct
import subprocess
import time
import zlib
from tempfile import TemporaryDirectory
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from . import design_browser, design_external, design_stability, inputs, png
from .browser import _open_input

PACKET_LIMIT = 48 * 1024**2
BATCH_LIMIT = 512 * 1024**2
PDF_LIMIT = 12 * 1024**2
MAX_PAGES = 32
_VERSION = 1
_BAD = (ValueError, KeyError, TypeError, OSError, RecursionError, OverflowError, IndexError, struct.error, zlib.error)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


# A shell shim can stay unchanged while the binary it delegates to is replaced.
# Select native executables in absolute PATH directories for both pinning and use.
_NATIVE_HEADERS = {bytes.fromhex(value) for value in
                   ("7f454c46", "cafebabe", "cafebabf", "cefaedfe", "cffaedfe",
                    "feedface", "feedfacf", "bebafeca", "bfbafeca")}


def _pdf_tool(name):
    for directory in os.get_exec_path():
        if not os.path.isabs(directory):
            continue
        candidate = Path(directory) / name
        try:
            resolved = candidate.resolve(strict=True)
            if resolved.is_file() and os.access(resolved, os.X_OK):
                with resolved.open("rb") as stream:
                    if stream.read(4) in _NATIVE_HEADERS:
                        return resolved
        except (OSError, RuntimeError):
            continue
    return None


def pdf_tools_identity():
    """Fingerprint the optional local print renderer used during core scoring."""
    result = {}
    for name in ("pdfinfo", "pdftoppm"):
        path = _pdf_tool(name)
        if path:
            with path.open("rb") as stream:
                result[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        else:
            result[name] = None
    return result


def _check_snapshot(root, baseline, target, baseline_digest, snapshot):
    if (inputs.inventory(root, baseline) != baseline_digest or
            inputs.inventory(root, target) != snapshot):
        raise ValueError("The staged inputs do not match the registered baseline and submitted snapshot.")


@contextmanager
def invocation(root, baseline_paths, target_paths, baseline_digest, snapshot, contract, requirements, cases,
               *, service_binding=None, batch=None, alias_cases=None, authority=None, request_id=None, run_id=None):
    if not all(design_external._digest(value) for value in (baseline_digest, snapshot, contract)):
        raise ValueError("Expected exact baseline, snapshot and contract digests.")
    with TemporaryDirectory(prefix="gargli-required-states-") as directory:
        base = Path(directory)
        staged, packets = base / "source", base / "observations"
        staged.mkdir(mode=0o700)
        packets.mkdir(mode=0o700)
        if service_binding is None:
            inputs.inventory(root, [*baseline_paths, *target_paths], copy_to=staged)
            _check_snapshot(staged, baseline_paths, target_paths, baseline_digest, snapshot)
        else:
            from . import design_components
            design_components.validate(service_binding)
            definition = service_binding["component_set"]
            child_ids = {s["case"] for r in requirements for s in r["states"]}
            if definition["target_snapshot"] != snapshot or not child_ids <= definition["required_routes"].keys():
                raise ValueError("The component routes must cover the submitted inventory and required states.")
            if (inputs.inventory(root, baseline_paths, copy_to=staged) != baseline_digest or
                    inputs.inventory(root, target_paths) != snapshot):
                raise ValueError("The local inputs do not match the reviewed submission.")
        entry_digests = {}
        for case in cases:
            for side in (("reference", "target") if service_binding is None else ("reference",)):
                entry = case[side]
                if entry not in entry_digests:
                    with _open_input(staged, entry) as source:
                        entry_digests[entry] = hashlib.file_digest(source, "sha256").hexdigest()
        request = {
            "version": _VERSION, "nonce": secrets.token_hex(32), "contract": contract,
            "baseline_sha256": baseline_digest, "snapshot": snapshot,
            "source_root": str(staged), "evidence_root": str(packets), "entries": entry_digests,
            "requirements": requirements, "cases": cases,
        }
        if authority is not None:
            request["host_challenge"] = {"request_id": inputs.word(request_id), "run_id": inputs.word(run_id),
                                         "issued_at_ms": time.time_ns() // 1_000_000}
        if batch is not None:
            request["batch"] = batch
            request["route_entries"] = [{side: case[side] for side in ("reference","target")}
                                        for case in alias_cases]
        if service_binding is not None:
            # Provide collection scope, never the expected identity vector.
            request["service_routes"] = {"routes": definition["routes"],
                                         "required_routes": definition["required_routes"]}
            if "navigation" in definition:
                request["service_routes"]["navigation"] = definition["navigation"]
        request_path = base / "request.json"
        request_path.write_bytes(_json(request))
        yield request_path, Batch(request, service_binding, authority=authority)
        if service_binding is None:
            _check_snapshot(staged, baseline_paths, target_paths, baseline_digest, snapshot)
        elif (inputs.inventory(staged, baseline_paths) != baseline_digest or
              inputs.inventory(root, target_paths) != snapshot):
            raise ValueError("The submitted deployment or staged reference inputs changed.")


def _selection(request, parent, child):
    group, = (group for group in request["requirements"] if group["id"] == parent)
    descriptor, = (state for state in group["states"] if state["case"] == child)
    case, = (case for case in request["cases"] if case["id"] == child)
    return descriptor, case


def _binding(request, parent, child):
    state, case = _selection(request, parent, child)
    return {"version": _VERSION, "nonce": request["nonce"], "contract": request["contract"],
            "baseline_sha256": request["baseline_sha256"], "snapshot": request["snapshot"],
            **({"host_challenge": request["host_challenge"]} if "host_challenge" in request else {}),
            **({"batch": request["batch"]} if "batch" in request else {}),
            "parent_id": parent, "case_id": child, "state": case["state"], "kind": state["kind"],
            "case_sha256": inputs.digest(case)}


def _envelope(request, parent, child, side, input_sha256, payload):
    if side not in ("reference", "target"):
        raise ValueError("Unknown side of design comparison.")
    _, case = _selection(request, parent, child)
    if side == "target" and "service_routes" in request:
        raise ValueError("Deployed targets require a fresh, attributable Chromium observation.")
    if not design_external._digest(input_sha256) or input_sha256 != request["entries"][case[side]]:
        raise ValueError("The observed source entry does not match the frozen inventory.")
    return {"binding": _binding(request, parent, child), "side": side,
            "input_sha256": input_sha256, "payload": payload}


def _origin(page):
    parts = urlsplit(page.url)
    if parts.scheme == "file":
        return "file://"
    if (parts.scheme in ("http", "https") and parts.hostname in
            ("localhost", "127.0.0.1", "::1", "gargli.invalid") and not (parts.username or parts.password)):
        return f"{parts.scheme}://{parts.netloc}"
    raise ValueError("A local state checker needs a reviewed file or loopback document.")


def _route_aliases(request, case, side, url):
    parts = urlsplit(url)
    document = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    stage = Path(request["source_root"])
    if parts.scheme == "file":
        expected = stage / case[side]
        if parts.netloc or Path(unquote(parts.path)) != expected:
            raise ValueError("File observations must use the frozen staged entry.")
        documents = ((item["reference"], (stage / item[side]).as_uri()) for item in request.get("route_entries", request["cases"]))
    else:
        # Resolve a site's relative entries only when its actual mount follows
        # the frozen file tree. Other live routes have only their explicitly
        # attested current entry mapped. Query and fragment remain significant.
        suffix = "/" + quote(case[side], safe="/")
        if not parts.path.endswith(suffix):
            return {document: case["reference"]}
        mount = parts.path[:-len(suffix)]
        documents = ((item["reference"], urlunsplit((parts.scheme, parts.netloc,
                     mount + "/" + quote(item[side], safe="/"), "", ""))) for item in request.get("route_entries", request["cases"]))
    destinations = {}
    for reference, destination in documents:
        destinations.setdefault(destination, set()).add(reference)
    return {dest: next(iter(refs)) for dest, refs in destinations.items() if len(refs) == 1}


def _measure(request, parent, child, side, page, *, after_keys=False, origin_of=_origin):
    from .design_live import _PageHealth

    _, case = _selection(request, parent, child)
    browser = page.context.browser
    if not browser or browser.browser_type.name != "chromium":
        raise ValueError("Expected an instrumented Chromium page.")
    viewport = case["viewport"]
    if page.evaluate("() => [innerWidth, innerHeight, devicePixelRatio, visualViewport.scale]") != [
            viewport["width"], viewport["height"], 1, 1]:
        raise ValueError("The observed browser viewport or device scale is not the registered one.")
    if len(page.frames) != 1:
        raise ValueError("A nested document needs a separately reviewed observation.")
    if case.get("toggle_count"):
        raise ValueError("This observation does not certify a toggle count proof.")
    origin = origin_of(page)
    pairs = _route_aliases(request, case, side, page.url)
    if after_keys:
        case = {**case, "actions": []}
    health = _PageHealth()
    page.on("pageerror", health.failed)
    page.on("requestfailed", health.request_failed)
    try:
        frame = design_browser._measure_page(
            page, health, case, side, case.get("excluded_regions", ()), pairs,
            expected_content=True, keep_scene=False, keep_png=True, origin_url=origin)
        if origin_of(page) != origin or health.issue or health.page_error:
            raise ValueError("The observed document left its reviewed local scope or failed.")
        return design_external._encode(frame)
    finally:
        page.remove_listener("pageerror", health.failed)
        page.remove_listener("requestfailed", health.request_failed)


def _screen_payload(request, parent, child, side, page, *, origin_of, reset_state=None,
                    print_backend=None,navigation_started=None,navigation_finished=None,workflow_backend=None):
    frame = _measure(request, parent, child, side, page, origin_of=origin_of)
    payload = {"frame":frame}
    _, case = _selection(request, parent, child)
    if "control_contracts" in case:
        from . import design_reviewed_controls
        def restored():
            return _measure(request, parent, child, side, page, after_keys=True, origin_of=origin_of)
        extra = {"workflow_backend": workflow_backend} if workflow_backend is not None else {}
        payload["reviewed_controls"] = design_reviewed_controls.capture(
            page, case, side, frame, restored, reset_state, request=request, print_backend=print_backend,
            navigation_started=navigation_started,navigation_finished=navigation_finished, **extra)
    if "form_contract" in case:
        from . import control_form_browser
        payload["form"]=control_form_browser.capture(_binding(request,parent,child),side,page,case,frame)
    return payload


def capture_screen(request, parent_id, case_id, side, page, *, input_sha256, reset_state=None,
                   print_backend=None, workflow_backend=None):
    """Measure the frozen selectors and any explicitly reviewed control transitions."""
    descriptor, _ = _selection(request, parent_id, case_id)
    if descriptor["kind"] != "screen":
        raise ValueError("Expected a registered screen state.")
    payload = _screen_payload(request,parent_id,case_id,side,page,origin_of=_origin,reset_state=reset_state,
                              print_backend=print_backend, workflow_backend=workflow_backend)
    return _envelope(request, parent_id, case_id, side, input_sha256, payload)


def _key_point(page, observe):
    # No text or raw user input leaves the private capture. The semantic marker
    # lets the trusted checker observe changes that do not move keyboard focus.
    focus = page.locator(":focus")
    if focus.count() > 1:
        raise ValueError("Ambiguous focused element.")
    semantic = focus.aria_snapshot() if focus.count() else "document"
    value = observe(page)
    if value is None or value == {} or value == [] or value == "":
        raise ValueError("The registered keyboard observer returned no measurement.")
    state = _json(value)
    if len(semantic.encode()) > 65536 or len(state) > 65536:
        raise ValueError("Keyboard observation exceeds bounds.")
    return {"focus": _sha(semantic.encode()), "outcome": _sha(state)}


def capture_keyboard(request, parent_id, case_id, side, page, *, input_sha256, observe):
    """Send the registered keys and record DOM focus and an observed business outcome."""
    payload = _keyboard_payload(request, parent_id, case_id, side, page, observe, _origin)
    return _envelope(request, parent_id, case_id, side, input_sha256, payload)


def _keyboard_payload(request, parent_id, case_id, side, page, observe, origin_of):
    descriptor, _ = _selection(request, parent_id, case_id)
    if descriptor["kind"] != "keyboard":
        raise ValueError("Expected a registered keyboard state.")
    frame = _measure(request, parent_id, case_id, side, page, origin_of=origin_of)
    name = "__gargli_keys_" + secrets.token_hex(16)
    page.evaluate("""key => {
      const events=[];
      const listener=e=>{if(e.isTrusted && e.key!=='Shift' && events.length<3)
        events.push({key:e.key,shift:e.shiftKey});};
      window.addEventListener('keydown', listener, true);
      window[key]={events, listener};
    }""", name)
    trace = []
    try:
        before = _key_point(page, observe)
        origin = origin_of(page)
        for key in descriptor.get("keys", ["Tab"]):
            page.keyboard.press(key)
            if origin_of(page) != origin:
                raise ValueError("Keyboard action left its reviewed local document.")
            events = page.evaluate("key=>window[key]?.events.splice(0)", name)
            event_key = {"Space":" ", "Shift+Tab":"Tab"}.get(key, key)
            if events != [{"key": event_key, "shift": key == "Shift+Tab"}]:
                raise ValueError("The registered keyboard input was not observed.")
            after = _key_point(page, observe)
            trace.append({"key": key, "before": before, "after": after})
            before = after
    finally:
        page.evaluate("""key=>{const e=window[key]; if(e){
          window.removeEventListener('keydown',e.listener,true); delete window[key];}}""", name)
    final_frame = _measure(request, parent_id, case_id, side, page, after_keys=True, origin_of=origin_of)
    return {"frame": frame, "final_frame": final_frame, "trace": trace}


def pdf_observation(request, parent_id, case_id, side, raw_pdf, *, input_sha256):
    """Attach the actual print output. Core rasterizes and compares every page."""
    state, _ = _selection(request, parent_id, case_id)
    if (state["kind"] != "a4" or not isinstance(raw_pdf, bytes) or
            not 0 < len(raw_pdf) <= PDF_LIMIT or not raw_pdf.startswith(b"%PDF-")):
        raise ValueError("Expected a bounded original PDF.")
    payload = {"pdf": base64.b64encode(raw_pdf).decode("ascii")}
    return _envelope(request, parent_id, case_id, side, input_sha256, payload)


def record_state(request, parent_id, case_id, *, reference, current, repeat_reference=None, repeat_current=None):
    """Publish one immutable child packet and return its bounded stdout reference."""
    binding = _binding(request, parent_id, case_id)
    parts = {"reference": reference, "current": current}
    if repeat_reference is not None or repeat_current is not None:
        if binding["kind"] == "a4" or repeat_reference is None or repeat_current is None:
            raise ValueError("A browser repeat needs two independent complete captures.")
        parts.update(repeat_reference=repeat_reference, repeat_current=repeat_current)
    for name, observation in parts.items():
        side = "reference" if name.endswith("reference") else "target"
        if observation.get("binding") != binding or observation.get("side") != side:
            raise ValueError("The observation is from a different state or invocation.")
    data = _json(parts)
    if len(data) > PACKET_LIMIT:
        raise ValueError("Oversize state observation.")
    folder = Path(request["evidence_root"])
    name = inputs.digest([parent_id, case_id]) + ".json"
    with inputs._directory(folder) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if sum(p.stat(follow_symlinks=False).st_size for p in folder.iterdir()) + len(data) > BATCH_LIMIT:
            raise ValueError("State observations exceed batch budget.")
        with (folder / name).open("xb") as out:
            out.write(data)
    return {"case": case_id, "packet_sha256": _sha(data)}


def _pdf_command(argv):
    # The two registered binaries receive only core-generated local paths.
    binary = _pdf_tool(argv[0])
    if binary is None:
        raise ValueError("The registered native Poppler tool is unavailable.")
    try:
        # A private regular file bounds memory even if a PDF contains large
        # document metadata. pdftoppm writes the actual raster to its own path.
        from tempfile import TemporaryFile
        with TemporaryFile() as result:
            subprocess.run([str(binary), *argv[1:]], env={**os.environ, "LC_ALL": "C"},
                           stdin=subprocess.DEVNULL, stdout=result, stderr=subprocess.DEVNULL,
                           timeout=30, check=True)
            result.seek(0)
            return result.read(65537)
    except (subprocess.SubprocessError, OSError) as exc:
        raise ValueError("Local PDF inspection did not complete.") from exc


def _pdf_sizes(raw, path):
    inputs.fields(raw, ("pdf",))
    encoded = raw["pdf"]
    if not isinstance(encoded, str) or len(encoded) > 4 * ((PDF_LIMIT + 2) // 3):
        raise ValueError("Invalid PDF payload size.")
    data = base64.b64decode(encoded, validate=True)
    if not 0 < len(data) <= PDF_LIMIT or not data.startswith(b"%PDF-"):
        raise ValueError("Original PDF bytes are required.")
    path.write_bytes(data)
    info = _pdf_command(["pdfinfo", "-f", "1", "-l", str(MAX_PAGES + 1), str(path)])
    # Info fields can include user-controlled document metadata; never emit it.
    if len(info) > 65536:
        raise ValueError("Oversize PDF page inventory.")
    counts = re.findall(rb"(?m)^Pages:\s*(\d+)[ \t]*$", info)
    sizes = re.findall(rb"(?m)^Page\s+(\d+) size:\s+([\d.]+) x ([\d.]+) pts\b", info)
    rotations = re.findall(rb"(?m)^Page\s+(\d+) rot:\s*(0|90|180|270)[ \t]*$", info)
    if (len(counts) != 1 or not 1 <= int(counts[0]) <= MAX_PAGES or
            len(sizes) != int(counts[0]) or len(rotations) != len(sizes)):
        raise ValueError("Missing or oversize page inventory.")
    result = []
    for i, ((number, width, height), (rot_page, rot)) in enumerate(zip(sizes, rotations), 1):
        w, h = float(width), float(height)
        if int(number) != i or int(rot_page) != i or not all(math.isfinite(v) and 0 < v <= 3072 for v in (w, h)):
            raise ValueError("Invalid PDF page geometry.")
        result.append((h, w) if int(rot) in (90, 270) else (w, h))
    return result, _sha(data)


def _pdf_page(path, index, size, batch):
    width, height = (math.ceil(n * 96 / 72) for n in size)
    if width * height > min(design_browser.MAX_PIXELS, batch.remaining_pixels):
        raise ValueError("Print state exceeds pixel budget.")
    prefix = path.with_suffix("")
    out = prefix.with_suffix(".png")
    _pdf_command(["pdftoppm", "-png", "-r", "96", "-f", str(index), "-l", str(index),
                  "-singlefile", str(path), str(prefix)])
    with out.open("rb") as stream:
        raw = stream.read(design_browser.MAX_ASSET + 1)
    out.unlink()
    if not 24 <= len(raw) <= design_browser.MAX_ASSET:
        raise ValueError("Missing rendered print page.")
    w, h = struct.unpack_from(">II", raw, 16)
    if w * h > min(batch.remaining_pixels, design_browser.MAX_PIXELS) or abs(width-w) > 1 or abs(height-h) > 1:
        raise ValueError("The PDF page raster disagrees with its physical dimensions.")
    batch.remaining_pixels -= w * h
    return png.parse(raw, {"width": w, "height": h})


def _print_result(reference, target, case, batch, *, identity=None):
    # Render page-by-page, including unpaired pages. The same Poppler invocation
    # computes the two rasters independently from the original print outputs.
    with TemporaryDirectory(prefix="gargli-print-") as directory:
        paths = [Path(directory) / f"{side}.pdf" for side in ("reference", "target")]
        (ref_sizes, ref_hash), (sizes, current_hash) = [
            _pdf_sizes(raw, path) for raw, path in zip((reference, target), paths)]
        for size in ref_sizes:
            if any(abs(v - e) > 1 for v, e in zip(sorted(size), (595.276, 841.89))):
                raise ValueError("The independent reference is not A4.")
        identity_errors = {}
        if identity is not None:
            from . import control_print

            for side, path, sizes_for_side in zip(("reference", "target"), paths, (ref_sizes, sizes)):
                identity_errors[side] = control_print.page_identity_errors(path, sizes_for_side, identity)
        pages = []
        for index in range(max(len(ref_sizes),len(sizes))):
            frames = [(_pdf_page(path, index + 1, sizeset[index], batch) if index < len(sizeset) else None)
                      for path, sizeset in zip(paths, (ref_sizes,sizes))]
            a, b = frames
            matching_size = (a is not None and b is not None and ref_sizes[index] == sizes[index] and
                             (a.width, a.height) == (b.width, b.height))
            fraction = (png.ComparisonBudget(design_browser.MAX_PIXELS).difference_fraction(a,b)
                        if matching_size else None)
            pages.append({"page":index + 1, "reference_sha256":a.sha256 if a else None,
                          "current_sha256":b.sha256 if b else None, "size_match":matching_size,
                          "changed_fraction":fraction})
    passed = not any(identity_errors.values()) and all(p["size_match"] and p["changed_fraction"] <= case.get("max_changed_fraction", 0) for p in pages)
    return {"status":"PASS" if passed else "FAIL", "code":"PRINT_MATCH" if passed else "PRINT_MISMATCH",
            "pages":pages, "reference_pdf_sha256":ref_hash, "target_pdf_sha256":current_hash,
            **({"print_identity_errors": identity_errors} if identity is not None else {})}


def _trace(value, keys):
    if not isinstance(value, list) or len(value) != len(keys) or not 1 <= len(keys) <= 32:
        raise ValueError("Incomplete keyboard trace.")
    previous = None
    for key, step in zip(keys, value, strict=True):
        inputs.fields(step, ("key","before","after"))
        if step["key"] != key or (previous is not None and step["before"] != previous):
            raise ValueError("Unexpected key or discontinuous focus sequence.")
        for point in (step["before"], step["after"]):
            inputs.fields(point, ("focus", "outcome"))
            if not all(design_external._digest(val) for val in point.values()):
                raise ValueError("Missing keyboard focus or outcome measurement.")
        previous = step["after"]
    return value


def _screen_pair(ref, current, case, batch, repeats, reviewed=None, repeat_reviewed=None, binding=None):
    def frame(value, side):
        return design_external._observation(value, case, side, batch, design_external.PACKET_VERSION)

    a, b = frame(ref, "reference"), frame(current, "target")
    if not a.content_observed:
        raise ValueError("The reference region lacks observed content.")
    diagnostics = []
    if reviewed is not None:
        from . import design_reviewed_controls
        if "form_contract" in case:
            from . import control_form_browser
            compare = control_form_browser.compare
        else:
            compare = design_reviewed_controls.compare
        b, diagnostics = compare(case,a,b,*reviewed,binding=binding,batch=batch)
    result = design_browser._difference(a, b, case, None)
    if repeats:
        # Validate offered material even when no repeat would be necessary.
        again_a, again_b = frame(repeats[0], "reference"), frame(repeats[1], "target")
        if reviewed is not None:
            again_b, repeated = compare(case,again_a,again_b,*repeat_reviewed,
                                                                binding=binding,batch=batch)
            if repeated != diagnostics:
                raise ValueError("Reviewed control results differed between observations.")
        result = design_stability.classify(result, a, b, lambda: again_a, lambda: again_b)
    else:
        result = design_stability.classify(result, a, b, design_external._repeat_unavailable,
                                           design_external._repeat_unavailable)
    details = result["visual_evidence"]
    if diagnostics:
        if any(row["status"] != "PASS" for row in diagnostics):
            result.update(status="FAIL", code="DESIGN_REVIEWED_CONTROL_MISMATCH")
            details["controls_match"] = False
        details["reviewed_controls"] = diagnostics
    return {"status": result["status"], "code": result["code"], "reference_sha256": a.pixels.sha256,
            "target_sha256": b.pixels.sha256, **{k: details[k] for k in (
                "changed_pixels", "unmatched_extent_pixels", "strict_pixels", "controls_match", "geometry_within_tolerance",
                "current_minus_reference_px", "threshold", "render_stability", "reviewed_controls") if k in details}}


def _screen_result(ref, current, case, state, batch, repeats, binding=None):
    keyboard = state["kind"] == "keyboard"
    fields = ("frame", "trace", "final_frame") if keyboard else ("frame",)
    review_field = ("form" if "form_contract" in case else
                    "reviewed_controls" if "control_contracts" in case else None)
    if review_field:
        if keyboard:
            raise ValueError("A reviewed control transition requires a grouped screen observation.")
        fields = (*fields,review_field)
    for observation in (ref, current, *(repeats or ())):
        inputs.fields(observation, fields)
    if case.get("toggle_count"):
        raise ValueError("The required toggle proof is not available for this state.")
    def pair(field):
        return [obs[field] for obs in repeats] if repeats else None

    outcome = _screen_pair(ref["frame"], current["frame"], case, batch, pair("frame"),
                           (ref[review_field],current[review_field]) if review_field else None,
                           pair(review_field) if review_field else None,binding)
    if keyboard:
        keys = state.get("keys", ["Tab"])
        expected, actual = _trace(ref["trace"], keys), _trace(current["trace"], keys)
        if not any(step["before"] != step["after"] for step in expected):
            raise ValueError("Reference keyboard trace did not establish a focus or state transition.")
        mismatched = [i+1 for i, (left, right) in enumerate(zip(expected, actual)) if left != right]
        after = _screen_pair(ref["final_frame"], current["final_frame"], {**case, "actions":[]}, batch,
                             pair("final_frame"))
        outcome["different_key_steps"] = mismatched
        outcome["final_frame"] = after
        statuses = (outcome["status"], after["status"])
        if repeats:
            for replay, trace in zip(repeats, (expected, actual)):
                if _trace(replay["trace"], keys) != trace:
                    outcome.update(status="UNVERIFIED", code="KEYBOARD_UNSTABLE")
                    return outcome
        if "UNVERIFIED" in statuses:
            outcome.update(status="UNVERIFIED", code="KEYBOARD_FRAME_UNVERIFIED")
        elif mismatched or "FAIL" in statuses:
            outcome.update(status="FAIL", code="KEYBOARD_MISMATCH")
    return outcome


class _ProofError(ValueError):
    """Stable refusal code safe to persist with an individual state."""


class Batch:
    def __init__(self, request, service_binding=None, *, authority=None):
        if ("host_challenge" in request) != (authority is not None):
            raise ValueError("The host challenge requires a frozen verification authority.")
        self.authority = authority
        self.request = request
        self.service_binding = service_binding
        self.groups = {r["id"]:r for r in request["requirements"]}
        self.remaining = BATCH_LIMIT
        self.remaining_pixels = 512 * 1024**2

    def _state(self, parent, state, proof):
        child = state["case"]
        _, case = _selection(self.request, parent, child)
        inputs.fields(proof, ("case", "packet_sha256"))
        if proof["case"] != child or not design_external._digest(proof["packet_sha256"]):
            raise _ProofError("STATE_RECEIPT_INVALID")
        folder = Path(self.request["evidence_root"])
        with _open_input(folder, inputs.digest([parent,child]) + ".json") as src:
            size = os.fstat(src.fileno()).st_size
            if not 0 < size <= min(self.remaining, PACKET_LIMIT):
                raise ValueError("State observation exceeds budget.")
            self.remaining -= size
            raw = src.read(size + 1)
        if len(raw) != size or _sha(raw) != proof["packet_sha256"]:
            raise _ProofError("STATE_PACKET_CHANGED")
        packet = json.loads(raw, object_pairs_hook=inputs._unique, parse_constant=inputs.invalid_constant)
        inputs.fields(packet, ("reference","current"), ("repeat_reference","repeat_current"))
        if ("repeat_reference" in packet) != ("repeat_current" in packet) or (
                "repeat_reference" in packet and state["kind"] == "a4"):
            raise ValueError("Expected a complete independent browser pair.")
        expected = _binding(self.request,parent,child)
        deployment_observations = {}
        host_receipts = {}
        for name, envelope in packet.items():
            side = "reference" if name.endswith("reference") else "target"
            deployed = self.service_binding is not None and side == "target"
            fields = ("binding", "side", "input_sha256", "payload")
            if self.authority is not None:
                if "host_evidence" not in envelope:
                    raise _ProofError("HOST_PROOF_UNAVAILABLE")
                fields = (*fields, "host_evidence")
            inputs.fields(envelope, (*fields, "deployment") if deployed else fields)
            source = self.request["snapshot"] if deployed else self.request["entries"][case[side]]
            if (inputs.digest(envelope["binding"]) != inputs.digest(expected) or envelope["side"] != side or
                    envelope["input_sha256"] != source):
                raise _ProofError("STATE_BINDING_MISMATCH")
            if self.authority is not None:
                from . import in_app_host

                try:
                    # Collisions across owners must invalidate *both* observations. The
                    # same ledger is joined across all batches before final scoring.
                    keys = in_app_host.verify(self.request, parent, child, side, envelope, self.authority, set(),
                                              repeat=name.startswith("repeat_"))
                except (ValueError, OSError) as error:
                    raise _ProofError("HOST_PROOF_INVALID") from error
                for key in keys:
                    self.transactions.setdefault("in-app:" + key, set()).add((parent, child, name))
                host_receipts[name] = inputs.digest(envelope["host_evidence"]["statement"])
            if deployed:
                from . import design_state_service
                evidence = design_state_service.verify(envelope, self.service_binding, self.service_audit)
                owner = (parent, child, name)
                for key in evidence.pop("_transaction_keys"):
                    self.transactions.setdefault(key, set()).add(owner)
                deployment_observations[name] = evidence
        ref, target = packet["reference"]["payload"], packet["current"]["payload"]
        if state["kind"] == "a4":
            result = _print_result(ref, target, case, self, identity=state.get("print_identity"))
        else:
            repeats = [packet[name]["payload"] for name in ("repeat_reference","repeat_current")] if "repeat_reference" in packet else None
            result = _screen_result(ref, target, case, state, self, repeats, expected)
            if case.get("control_contracts"):
                for name,envelope in packet.items():
                    for sample in envelope["payload"]["reviewed_controls"]:
                        activation=sample["activation"] or {}
                        if activation.get("kind")=="print_job":
                            print_proof=activation["proof"]
                            tokens=("print-job:"+print_proof["job_id"],
                                    "native-save:"+print_proof["native_receipt_sha256"],
                                    "preview-target:"+print_proof["preview_target_sha256"])
                            preview=print_proof["service_receipt_sha256"]
                            if preview is not None:
                                if self.service_binding is None or not name.endswith("current"):
                                    raise ValueError("A local print job cannot claim a deployed preview receipt.")
                                # Several controls in this exact captured view may use its one
                                # preview; a different state, side or repeat needs its own.
                                self.transactions.setdefault("print-preview:"+preview,set()).add((parent,child,name))
                        elif activation.get("kind") == "workflow":
                            from . import control_effects

                            tokens = control_effects.transaction_keys(activation)
                        elif activation.get("kind")=="navigation":
                            tokens=("navigation:"+activation["capture_id"],)
                        else:
                            continue
                        for token in tokens:
                            self.transactions.setdefault(token,set()).add((parent,child,name+":"+sample["id"]))
        if host_receipts:
            result["in_app_host"] = {"statements_sha256": host_receipts,
                                     "authority_sha256": inputs.digest(self.authority)}
        if deployment_observations:
            result["deployment_observation"] = deployment_observations["current"]
            if len(deployment_observations) > 1:
                result["deployment_repeat"] = deployment_observations["repeat_current"]
        return {**result, "packet_sha256":proof["packet_sha256"]}

    def _parent(self, parent, rows):
        required = self.groups[parent]["states"]
        ids = {state["case"] for state in required}
        proofs = {}
        invalid = False
        try:
            inputs.fields(rows, ("id","status","states"))
            if (rows["status"] != "OBSERVED" or not isinstance(rows["states"],list) or
                    len(rows["states"]) > 2 * len(required)):
                raise ValueError("Invalid state receipt inventory.")
            for proof in rows["states"]:
                if not isinstance(proof,dict) or not isinstance(proof.get("case"),str) or proof["case"] not in ids:
                    invalid = True
                    continue
                child = proof["case"]
                proofs[child] = None if child in proofs else proof
        except _BAD:
            invalid = True
        results = []
        for state in required:
            child = state["case"]
            try:
                if child not in proofs:
                    raise _ProofError("STATE_NOT_REPORTED")
                if proofs[child] is None:
                    raise _ProofError("STATE_DUPLICATE")
                result = self._state(parent, state, proofs[child])
            except _ProofError as error:
                result = {"status": "UNVERIFIED", "code": error.args[0]}
            except FileNotFoundError:
                result = {"status": "UNVERIFIED", "code": "STATE_PACKET_MISSING"}
            except _BAD:
                result = {"status": "UNVERIFIED", "code": "STATE_EVIDENCE_UNVERIFIED"}
            results.append({"case": child, "kind":state["kind"], **result})
        return self._verdict(results, invalid)

    @staticmethod
    def _verdict(results, invalid):
        counts = {s:sum(r["status"] == s for r in results) for s in ("PASS","FAIL","UNVERIFIED")}
        status = ("UNVERIFIED" if invalid or not results or counts["UNVERIFIED"] else
                  "FAIL" if counts["FAIL"] else "PASS")
        return {"status":status, "code":{"PASS":"DESIGN_MATCH","FAIL":"DESIGN_MISMATCH",
                "UNVERIFIED":"DESIGN_STATE_UNVERIFIED"}[status],
                "observed":f"Required states: {counts['PASS']} matched, {counts['FAIL']} differed, "
                           f"{counts['UNVERIFIED']} unverified.",
                "evidence":"sha256:" + inputs.digest(results), "state_results":results}

    def score(self, report, requested_parent_ids, *, service_audit=None):
        self.service_audit = service_audit
        self.transactions = {}
        requested = set(requested_parent_ids)
        rows = {}
        try:
            inputs.fields(report, ("cases",))
            if not isinstance(report["cases"],list) or len(report["cases"]) > len(requested):
                raise ValueError("Invalid parent receipt inventory.")
            for row in report["cases"]:
                parent = row["id"]
                if parent not in requested or parent in rows:
                    raise ValueError("Unowned or duplicated parent receipt.")
                rows[parent] = row
        except _BAD:
            rows.clear()
        results = {parent:self._parent(parent, rows.get(parent)) for parent in requested_parent_ids}
        reused = {(parent, child) for owners in self.transactions.values() if len(owners) > 1
                  for parent, child, _ in owners}
        for parent in {parent for parent, _ in reused}:
            children = results[parent]["state_results"]
            for i, child in enumerate(children):
                if (parent, child["case"]) in reused:
                    children[i] = {"case": child["case"], "kind": child["kind"],
                                   "status": "UNVERIFIED", "code": "STATE_RESPONSE_REPLAY"}
            results[parent] = self._verdict(children, True)
        return results
