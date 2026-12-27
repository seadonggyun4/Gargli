"""Ephemeral observation exchange with an operator-selected external Chromium checker.

The checker is trusted to capture the actual response, inspect its independent
deployment evidence and run the approved Chromium interactions. Core binds that
observation to one invocation and re-scores the measured pair. Raw page pixels,
accessible names, form metadata and URLs are never written to the QA history.
"""
import base64
import fcntl
from contextlib import ExitStack, contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import struct
from tempfile import TemporaryDirectory

from . import design_axes, design_browser, design_controls, design_stability, design_styles, inputs, png
from .browser import _open_input


# Raw pairs are sidecars rather than stdout so batching realistic page captures
# does not consume the ordinary cases-json report limit. Parse one pair at a time.
PACKET_VERSION = 2
PACKET_LIMIT = 24 * 1024**2
BATCH_LIMIT = 256 * 1024**2
# Bound scoring work even for fully compressible, maximum-area screen captures.
BATCH_PIXELS = 64 * design_browser.MAX_PIXELS


class ReferenceUnavailable(ValueError):
    """The staged copy cannot certify the baseline frozen at registration."""


def _check_baseline(root, paths, sha, *, copy_to=None):
    try:
        observed = inputs.inventory(root, paths, copy_to=copy_to)
    except (OSError, ValueError) as error:
        raise ReferenceUnavailable("Cannot read the frozen design baseline.") from error
    if observed != sha:
        raise ReferenceUnavailable("The design baseline changed during capture.")


@contextmanager
def invocation(root, baseline, baseline_sha256, cases, *, component_set=None):
    with ExitStack() as resources:
        try:
            directory = Path(resources.enter_context(TemporaryDirectory(prefix="gargli-live-design-")))
            reference, evidence = directory / "reference", directory / "observations"
            reference.mkdir()
            evidence.mkdir()
            _check_baseline(root, baseline, baseline_sha256, copy_to=reference)
            request = {"version": 1, "nonce": secrets.token_hex(32), "baseline_sha256": baseline_sha256,
                       "baseline": baseline, "reference_root": str(reference), "evidence_root": str(evidence),
                       "cases": cases}
            if component_set is not None:
                # The browser receives route selectors only. Actual service identities
                # must come independently from the responses and the probe.
                request["component_routes"] = component_set["routes"]
            path = directory / "request.json"
            path.write_text(json.dumps(request, allow_nan=False), encoding="utf-8")
        except OSError as error:
            raise ReferenceUnavailable("Could not stage the registered design source.") from error
        yield path, Batch(request, component_set=component_set)
        _check_baseline(reference, baseline, baseline_sha256)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _digest(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _packet_name(case_id):
    return _sha(case_id.encode("utf-8")) + ".json"


def _encode(frame):
    if not isinstance(frame.png_bytes, bytes) or not 0 < len(frame.png_bytes) <= design_browser.MAX_ASSET:
        raise ValueError("Expected the scored Chromium PNG bytes.")
    data = {"png": base64.b64encode(frame.png_bytes).decode("ascii"), "box": frame.box,
            "origin": frame.content_origin, "position_space": frame.position_space,
            "extent": frame.scroll_extent, "masked": frame.masked,
            "content": frame.content_observed, "controls": frame.controls, "boxes": frame.control_boxes,
            "effects": frame.action_effects, "styles": frame.styles, "tables": frame.tables}
    if frame.surface_evidence is not None:
        data["surface_evidence"] = frame.surface_evidence
    return data


def record(request, case_id, reference_obs, target_obs, *, service_identity, target_url_sha256,
           viewport, response_evidence, document_url_sha256, promotions=(), promotion_issues=()):
    """Emit the exact native response observation for one case in a fresh checker invocation."""
    case = next(case for case in request["cases"] if case["id"] == case_id)
    context = {"nonce": request["nonce"], "case_sha256": inputs.digest(case)}
    packet = {**context, "version": PACKET_VERSION, "case_id": case_id, "baseline_sha256": request["baseline_sha256"],
              "service_identity": service_identity, "target_url_sha256": target_url_sha256,
              "document_url_sha256": document_url_sha256, "viewport": viewport, "response_evidence": response_evidence,
              "reference": _encode(reference_obs), "current": _encode(target_obs),
              "promotions": promotions, "promotion_issues": promotion_issues}
    data = json.dumps(packet, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(data) > PACKET_LIMIT:
        raise ValueError("External design capture exceeded the per-case evidence budget.")
    # One invocation may collect several screens in parallel. Reserve the byte
    # budget while publishing, before a checker can fill the temporary volume.
    evidence_root = Path(request["evidence_root"])
    with inputs._directory(evidence_root) as dirfd:
        fcntl.flock(dirfd, fcntl.LOCK_EX)
        size = sum(p.stat(follow_symlinks=False).st_size for p in evidence_root.iterdir())
        if size + len(data) > BATCH_LIMIT:
            raise ValueError("External design captures exceeded the invocation evidence budget.")
        with (evidence_root / _packet_name(case_id)).open("xb") as out:
            out.write(data)
    return {"id": case_id, "status": "OBSERVED", "observed": "Chromium captured a deployed design case.",
            "service_identity": service_identity, "design_observation": {**context, "packet_sha256": _sha(data)}}


def _number(value):
    return type(value) in (float, int) and -1_000_000 <= value <= 1_000_000


def _coordinates(value, keys):
    if not isinstance(value, dict) or value.keys() != set(keys) or not all(_number(v) for v in value.values()):
        raise ValueError("Incomplete geometry measurement.")
    return value


def _route(value):
    return (isinstance(value, list) and len(value) == 3
            and all(isinstance(x, str) and len(x) <= 8192 for x in value))


def _controls(rows, boxes):
    if (not isinstance(rows, list) or len(rows) > design_browser.MAX_CONTROLS
            or not isinstance(boxes, list) or len(boxes) != len(rows)):
        raise ValueError("Incomplete visible control inventory.")
    capabilities = {"input_kind", "multiple", "readonly", "tab_index", "inert", "destination", "browsing_context",
                    "download", "button_action", "form_method", "form_destination"}
    for control, box in zip(rows, boxes):
        inputs.fields(control, ("role", "name", "states", "identity", "capabilities"))
        if (not isinstance(box, list) or len(box) != 4 or not all(_number(n) for n in box)
                or min(box[2:]) <= 0 or not isinstance(control["role"], str) or not control["role"]
                or not isinstance(control["name"], str) or len(control["name"]) > 8192
                or not isinstance(control["identity"], list) or len(control["identity"]) != 2
                or not all(isinstance(s, str) and len(s) <= 8192 for s in control["identity"])):
            raise ValueError("Invalid control observation.")
        states = control["states"]
        inputs.fields(states, (*design_controls._STATES, "exposed"))
        if type(states["exposed"]) is not bool or any(v is not None and type(v) not in (bool, str) for v in states.values()):
            raise ValueError("Invalid accessibility states.")
        features = control["capabilities"]
        if not isinstance(features, dict) or not {"tab_index", "inert"} <= features.keys() <= capabilities:
            raise ValueError("Incomplete control capabilities.")
        if type(features["tab_index"]) is not int or type(features["inert"]) is not bool:
            raise ValueError("Invalid control capabilities.")
        for name, value in features.items():
            if name in ("destination", "form_destination"):
                if not _route(value):
                    raise ValueError("Invalid control destination.")
                features[name] = tuple(value)  # native sequence alignment uses hashable route keys
            elif type(value) not in (str, int, bool):
                raise ValueError("Invalid control capability.")
        # The native matching algorithm compares ordered state entries for anchors.
        control["states"] = {k: states[k] for k in (*design_controls._STATES, "exposed")}


def _surface_observation(evidence, case, side, space, box, png_size):
    """Check the measured viewport rectangles against the frozen scope and full raster."""
    inputs.fields(evidence, ("root", "region", "scroll", "clip", "preserve_regions", "whole_surface", "shell_presence"))
    axes = ("x", "y", "width", "height")
    root, region = (_coordinates(evidence[key], axes) for key in ("root", "region"))
    scroll = _coordinates(evidence["scroll"], ("x", "y"))
    clip = _coordinates(evidence["clip"], axes)
    if min(root["width"], root["height"], region["width"], region["height"]) <= 0:
        raise ValueError("Expected visible content and retained region rectangles.")
    surface = case["content_surface"]
    presence = evidence["shell_presence"]
    inputs.fields(presence, surface["preserve_regions"])
    absent = surface.get("absent_regions", {}).get(side, ())
    for region_id, count in presence.items():
        if type(count) is not int or not 0 <= count <= 64 or (count == 0) != (region_id in absent):
            raise ValueError("The observed host region presence differs from the registered side.")
    if (evidence["preserve_regions"] != surface["preserve_regions"]
            or type(evidence["whole_surface"]) is not bool):
        raise ValueError("The observed surface does not match the registered shell exclusions.")
    whole = case[side + "_selector"].strip().lower() in ("body", "html", ":root")
    if whole != evidence["whole_surface"] or whole and root != region:
        raise ValueError("Incomplete registered content surface.")
    if any(box[dim] != region[dim] for dim in ("width", "height")):
        raise ValueError("Retained region size differs from its measurement.")
    for axis, size in (("x", "width"), ("y", "height")):
        if space == "viewport" and (region[axis] < 0 or region[axis] + region[size] > case["viewport"][size]):
            raise ValueError("The complete fixed region is not visible in the registered viewport.")
        local = region[axis] - root[axis] if space == "content" else region[axis]
        if box[axis] != local:
            raise ValueError("Retained region position differs from its measured frame.")
        start = region[axis] + scroll[axis]
        if clip[axis] != math.floor(start) or clip[size] != math.ceil(start + region[size]) - clip[axis]:
            raise ValueError("Invalid CSS pixel crop for the observed surface.")
    if (any(type(n) is not int for n in clip.values()) or min(clip["x"], clip["y"]) < 0
            or (clip["width"], clip["height"]) != png_size):
        raise ValueError("Captured PNG must cover the entire measured region.")


def _observation(data, case, side, batch, version):
    fields = ["png", "box", "origin", "extent", "masked", "content", "controls", "boxes", "effects", "styles", "tables"]
    surface = "content_surface" in case
    if version == PACKET_VERSION:
        fields.append("position_space")
    if surface:
        fields.append("surface_evidence")
    inputs.fields(data, fields)
    box = _coordinates(data["box"], ("x", "y", "width", "height"))
    if version == 1:
        # Legacy producers did not measure the CSS positioning frame. Its
        # projected receipt may expose pixel mismatches but cannot verify position.
        _coordinates(data["origin"], ("x", "y"))
        space, origin = "unknown", None
    else:
        space = data["position_space"]
        allowed = ("content", "viewport") if surface else ("viewport", "document", "unknown")
        if space not in allowed or (space != "document" and data["origin"] is not None):
            raise ValueError("Invalid position coordinate space or content origin.")
        origin = None if data["origin"] is None else _coordinates(data["origin"], ("x", "y"))
    extent = _coordinates(data["extent"], ("scrollWidth", "scrollHeight"))
    if min(box["width"], box["height"]) <= 0 or any(type(x) is not int or x < 0 for x in extent.values()):
        raise ValueError("Invalid raster extent.")
    if type(data["masked"]) is not bool or type(data["content"]) is not bool:
        raise ValueError("Missing region observations.")
    if data["masked"] and not any(r.get(side + "_selector") and not r.get("preserve_layout")
                                  for r in case.get("excluded_regions", [])):
        raise ValueError("Undeclared excluded region.")
    if not isinstance(data["png"], str) or len(data["png"]) > 4 * ((design_browser.MAX_ASSET + 2) // 3):
        raise ValueError("Invalid capture size.")
    raw = base64.b64decode(data["png"], validate=True)
    if not 24 <= len(raw) <= design_browser.MAX_ASSET:
        raise ValueError("Invalid capture size.")
    w, h = struct.unpack_from(">II", raw, 16)
    if min(w, h) < 1 or max(w, h) > 8192 or w * h > design_browser.MAX_PIXELS:
        raise ValueError("Invalid image dimensions.")
    if surface:
        _surface_observation(data["surface_evidence"], case, side, space, box, (w, h))
    if w * h > batch.remaining_pixels:
        raise ValueError("External design pixel processing budget exceeded.")
    batch.remaining_pixels -= w * h
    # A full document capture measures scroll extent, while a region measures its border box.
    if not any(abs(w - a) <= 1 and abs(h - b) <= 1 for a, b in (
            (math.ceil(box["width"]), math.ceil(box["height"])), (extent["scrollWidth"], extent["scrollHeight"]))):
        raise ValueError("Captured pixels and measured element dimensions do not correspond.")
    pixels = png.parse(raw, {"width": w, "height": h})
    _controls(data["controls"], data["boxes"])
    effects, actions = data["effects"], case.get("actions", [])
    if not isinstance(effects, list) or len(effects) != len(actions):
        raise ValueError("Missing declared interaction observations.")
    for effect, action in zip(effects, actions):
        kind = action["kind"]
        inputs.fields(effect, ("navigation",) if kind == "click" else ("navigation", "effect"))
        if effect["navigation"] is not None and not _route(effect["navigation"]):
            raise ValueError("Invalid navigation observation.")
        if kind != "click" and not (_digest(effect["effect"]) if kind == "fill" else type(effect["effect"]) is bool):
            raise ValueError("No verified declared interaction effect.")
    styles, tables = data["styles"], data["tables"]
    if not isinstance(styles, dict) or styles.keys() - set(design_styles._ROLES):
        raise ValueError("Invalid design style sample.")
    for sample in styles.values():
        inputs.fields(sample, ("css", "owner"))
        if (sample["owner"] not in design_styles._OWNERS or not isinstance(sample["css"], dict)
                or any(k not in design_styles._PROPERTIES or not design_styles._valid(k, v)
                       for k, v in sample["css"].items())):
            raise ValueError("Invalid sampled CSS properties.")
    if tables is not None and not design_axes._valid_tables(tables):
        raise ValueError("Invalid bounded table measurements.")
    return design_browser._Observation(box, pixels, data["controls"], origin, extent, data["masked"], styles,
                                       data["content"], data["boxes"], tables=tables, action_effects=effects,
                                       position_space=space, surface_evidence=data.get("surface_evidence"))


_RESOURCE_TYPES = frozenset(("document", "stylesheet", "image", "media", "font", "script", "texttrack",
                             "xhr", "fetch", "eventsource", "websocket", "manifest", "other"))


def _response_evidence(rows, identity, document_digest):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 64:
        raise ValueError("Missing attributed network responses for the captured scene.")
    for witness in rows:
        inputs.fields(witness, ("url_sha256", "status", "resource_type", "service_identity"))
        if (not _digest(witness["url_sha256"]) or type(witness["status"]) is not int
                or not 200 <= witness["status"] < 300 or witness["resource_type"] not in _RESOURCE_TYPES
                or witness["service_identity"] != identity):
            raise ValueError("A business response is missing attribution to the selected deployment.")
    if not any(r["resource_type"] == "document" and r["url_sha256"] == document_digest for r in rows):
        raise ValueError("The captured main document has no attributed response.")
    return rows


def _repeat_unavailable():
    raise ValueError("An independent live repeat was not recorded.")


class Batch:
    def __init__(self, request, *, component_set=None):
        self.component_set = component_set
        self.request = request
        self.cases = {c["id"]: c for c in request["cases"]}
        self.remaining = BATCH_LIMIT
        self.remaining_pixels = BATCH_PIXELS

    def score(self, row, preview_budget):
        case = self.cases[row["id"]]
        proof = row.get("design_observation")
        inputs.fields(proof, ("nonce", "case_sha256", "packet_sha256"))
        case_hash = inputs.digest(case)
        if (row["status"] != "OBSERVED" or proof["nonce"] != self.request["nonce"]
                or proof["case_sha256"] != case_hash or not _digest(proof["packet_sha256"])):
            raise ValueError("The observation does not belong to this invocation and case.")
        with _open_input(Path(self.request["evidence_root"]), _packet_name(case["id"])) as src:
            size = os.fstat(src.fileno()).st_size
            if not 0 < size <= min(self.remaining, PACKET_LIMIT):
                raise ValueError("Design evidence budget exceeded.")
            self.remaining -= size
            raw = src.read(size + 1)
        if len(raw) != size or _sha(raw) != proof["packet_sha256"]:
            raise ValueError("The design observation bytes changed.")
        packet = json.loads(raw, object_pairs_hook=inputs._unique, parse_constant=inputs.invalid_constant)
        inputs.fields(packet, ("nonce", "case_sha256", "version", "case_id", "baseline_sha256", "service_identity",
                               "target_url_sha256", "document_url_sha256", "viewport", "response_evidence",
                               "reference", "current", "promotions", "promotion_issues"))
        version = packet["version"]
        if (type(version) is not int or version not in (1, PACKET_VERSION)
                or (version == 1 and "content_surface" in case) or packet["nonce"] != self.request["nonce"]
                or packet["case_sha256"] != case_hash or packet["case_id"] != case["id"]
                or packet["baseline_sha256"] != self.request["baseline_sha256"]
                or inputs.digest(packet["viewport"]) != inputs.digest(case["viewport"])
                or packet["service_identity"] != row["service_identity"] or not _digest(packet["target_url_sha256"])):
            raise ValueError("Incorrect design observation binding.")
        if self.component_set is None:
            witnesses = _response_evidence(packet["response_evidence"], row["service_identity"], packet["document_url_sha256"])
        else:
            from . import design_components
            if row["service_identity"] is not None:
                raise ValueError("Component observations must not claim a shared deployment identity.")
            witnesses = design_components.witnesses(self.component_set, case["id"],
                                                    packet["response_evidence"], packet["document_url_sha256"])
        reference = _observation(packet["reference"], case, "reference", self, version)
        current = _observation(packet["current"], case, "target", self, version)
        promotions, issues = packet["promotions"], packet["promotion_issues"]
        if (not isinstance(promotions, list) or len(promotions) > design_browser.MAX_CONTROLS or
                any(not isinstance(pair, list) or len(pair) != 2 or
                    any(type(i) is not int or not 0 <= i <= design_browser.MAX_CONTROLS for i in pair) for pair in promotions)):
            raise ValueError("Invalid tested toggle promotion.")
        if (not isinstance(issues, list) or len(issues) > design_browser.MAX_CONTROLS or
                any(not isinstance(issue, dict) or issue.get("reason") not in _PROMOTION_ISSUES
                    or issue.keys() - {"reason", "position", "count"} or
                    any(type(i) is not int or not 0 <= i <= design_browser.MAX_CONTROLS
                        for k, i in issue.items() if k != "reason") for issue in issues)):
            raise ValueError("Invalid tested toggle outcome.")
        if (case.get("toggle_count") and not promotions
                and not any(issue["reason"] == "collection_not_proved" for issue in issues)):
            raise ValueError("Missing required toggle count evidence.")
        result = design_browser._difference(reference, current, case, preview_budget,
                                            promotions=promotions, promotion_issues=issues)
        result = design_stability.classify(result, reference, current, _repeat_unavailable, _repeat_unavailable)
        result["external_design"] = {"version": 1, **proof, "baseline_sha256": packet["baseline_sha256"],
                                     "target_url_sha256": packet["target_url_sha256"],
                                     "document_url_sha256": packet["document_url_sha256"], "response_evidence": witnesses}
        return result


_PROMOTION_ISSUES = frozenset({
    "ambiguous_match", "ambiguous_group", "ambiguous_order", "label_difference", "filtered_results",
    "selection_appearance", "pressed_state", "probe_budget", "probe_side_effect", "collection_count",
    "collection_not_proved", "reference_no_transition", "keyboard_effect", "scene_not_restored", "probe_unavailable",
})
