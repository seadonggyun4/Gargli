"""Optional, bounded observations from a configured layout checker, independent of grading."""
import json
import math
import re

from . import inputs


MAX_NODES = 16
MAX_BYTES = 16 * 1024
TAGS = set("""body main section article aside header footer nav dialog div span p h1 h2 h3 h4 h5 h6
label form fieldset legend button input textarea select output table caption thead tbody tfoot tr td th
ul ol li a img svg i b strong small time dl dt dd other""".split())
ALIGNMENTS = {"center", "start", "end", "stretch", "baseline", "space-between", "space-around",
              "space-evenly", "other"}
STYLES = {"display": {"flex", "grid", "block", "inline", "table", "other"},
          "direction": {"row", "row-reverse", "column", "column-reverse", "none"},
          "align": ALIGNMENTS, "justify": ALIGNMENTS, "numeric": {"tabular", "proportional", "normal", "other"}}
BOX_LIMIT = 1_000_000


class Budget:
    """Bound the JSON bytes of retained layout reports across one submission."""

    def __init__(self, limit=96 * 1024):
        self.remaining = limit

    def retain(self, record):
        size = len(json.dumps(record, separators=(",", ":"), ensure_ascii=True))
        if size > MAX_BYTES:
            raise ValueError("Layout case record exceeds byte limit")
        if size > self.remaining:
            return False
        self.remaining -= size
        return True


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high and math.isfinite(value)


def _count(value, low, high):
    return type(value) is int and low <= value <= high


def _visibility(box, viewport):
    x, y, w, h = box
    if x + w <= 0 or y + h <= 0 or x >= viewport["width"] or y >= viewport["height"]:
        return "outside"
    if x >= 0 and y >= 0 and x + w <= viewport["width"] and y + h <= viewport["height"]:
        return "inside"
    return "partial"


def _side(value, viewport):
    inputs.fields(value, ("box", "visibility", "lines", "declared_width", "shrink", *STYLES))
    box = value["box"]
    if (not isinstance(box, list) or len(box) != 4 or not all(_number(n, -BOX_LIMIT, BOX_LIMIT) for n in box)
            or box[2] <= 0 or box[3] <= 0 or value["visibility"] != _visibility(box, viewport)):
        raise ValueError("Invalid layout bounds or viewport intersection")
    if (value["lines"] is not None and not _count(value["lines"], 1, 256)
            or value["declared_width"] is not None and not _number(value["declared_width"], 0, BOX_LIMIT)
            or value["shrink"] is not None and not _number(value["shrink"], 0, 1024)
            or any(not isinstance(value[k], str) or value[k] not in allowed for k, allowed in STYLES.items())):
        raise ValueError("Invalid layout measurement")


def reported(record, case, visual):
    """Keep only the fixed wire vocabulary. No text, selectors, paths or proposed repairs are accepted."""
    hashes = ("state_sha256", "basis_sha256", "reference_sha256", "current_sha256")
    inputs.fields(record, ("version", "case_id", "viewport", *hashes, "matched", "ambiguous", "truncated", "nodes"))
    if (type(record["version"]) is not int or record["version"] != 1 or record["case_id"] != case
            or not 1 <= len(case) <= 128 or not case.isprintable() or case.strip() != case
            or any(not isinstance(record[k], str) or not re.fullmatch("[0-9a-f]{64}", record[k]) for k in hashes)):
        raise ValueError("Invalid layout case or capture identity")
    viewport = record["viewport"]
    inputs.fields(viewport, ("width", "height"))
    if not all(_count(value, 1, inputs.MAX_VIEWPORT) for value in viewport.values()):
        raise ValueError("Invalid layout viewport")
    if not visual or any(record[k] != visual[k] for k in ("viewport", "reference_sha256", "current_sha256")):
        raise ValueError("Layout and scored capture disagree")
    nodes = record["nodes"]
    if (not isinstance(nodes, list) or len(nodes) > MAX_NODES or not _count(record["matched"], len(nodes), 1200)
            or not _count(record["ambiguous"], 0, 1200) or record["matched"] + record["ambiguous"] > 1200
            or type(record["truncated"]) is not bool or len(nodes) < record["matched"] and not record["truncated"]):
        raise ValueError("Invalid layout sample")
    seen = set()
    for i, node in enumerate(nodes):
        inputs.fields(node, ("id", "parent", "direct", "tag", "match", "reference", "current"))
        # Parents precede children; a cycle or a cross-case node cannot enter the graph.
        if (node["id"] != f"n{i}" or type(node["direct"]) is not bool
                or (node["parent"] is None and node["direct"])
                or (node["parent"] is not None and node["parent"] not in seen)
                or node["tag"] not in TAGS or node["match"] not in ("semantic", "structure")):
            raise ValueError("Invalid matched layout node")
        for side in ("reference", "current"):
            _side(node[side], viewport)
        seen.add(node["id"])
    return {"source": "checker", **record}


def _delta(node, axis):
    return node["current"]["box"][axis] - node["reference"]["box"][axis]


def _ancestors(node, graph):
    while node["parent"] is not None:
        node = graph[node["parent"]]
        yield node["id"]


def _center_anchor(node, parent, viewport):
    # A direct centered child can have a constant offset from its parent's
    # geometric middle (e.g. asymmetric padding). Check both the computed axis
    # and the observed position across captures, allowing that fixed offset.
    centers, offsets = [], []
    for side in ("reference", "current"):
        y, h = node[side]["box"][1::2]
        center = y + h / 2
        centers.append(center)
        if node["direct"] and parent:
            p = parent[side]
            if p["display"] == "flex":
                alignment = p["justify"] if p["direction"].startswith("column") else p["align"]
            else:
                alignment = p["align"] if p["display"] == "grid" else None
            if alignment == "center":
                offsets.append(center - (p["box"][1] + p["box"][3] / 2))
    if len(offsets) == 2 and abs(offsets[0] - offsets[1]) <= 1:
        return "parent"
    if all(abs(center - viewport["height"] / 2) <= 1 for center in centers):
        return "viewport"
    return None


def _descendant_change(node, graph, top_shift):
    descendants = [child for child in graph.values() if node["id"] in _ancestors(child, graph)]
    visible = [child for child in descendants if child["current"]["visibility"] != "outside"
               and child["reference"]["visibility"] != "outside" and abs(_delta(child, 1) - top_shift) <= 1]
    # Prefer an independently located child over a wrapper which fills the containing box.
    visible.sort(key=lambda n: (n["tag"] in {"div", "body", "main", "span", "section"},
                                n["current"]["visibility"] != "inside"))
    dh = _delta(node, 3)
    resizing = [child for child in descendants if abs(_delta(child, 3)) >= 1 and _delta(child, 3) * dh > 0]
    resizing.sort(key=lambda n: (abs(_delta(n, 3) - dh), n["current"]["lines"] == n["reference"]["lines"]))
    return visible[:1], resizing[:1]


def _wrapping_sibling(node, siblings):
    for other in siblings:
        if not other["direct"] or other["parent"] != node["parent"] or other is node:
            continue
        ref, cur = other["reference"], other["current"]
        if (ref["lines"] is not None and cur["lines"] is not None and cur["lines"] < ref["lines"]
                and _delta(other, 2) > 0):
            return other
    return None


def _constrained_width(node, parent):
    r, c = node["reference"], node["current"]
    return (parent and node["direct"] and parent["current"]["display"] == "flex"
            and parent["current"]["direction"].startswith("row") and c["declared_width"] is not None
            and c["declared_width"] == r["declared_width"] and (c["shrink"] or 0) > 0
            and _delta(node, 2) <= -1 and c["declared_width"] - c["box"][2] >= 1)


def describe(record):
    """Present measured facts separately from geometry-compatible explanations."""
    graph = {n["id"]: n for n in record["nodes"]}
    hypotheses, ranks = {}, {}

    def note(kind, nodes, explanation, rank=0):
        if kind not in ranks or rank > ranks[kind]:
            ranks[kind] = rank
            hypotheses[kind] = {"kind": kind, "nodes": [n["id"] for n in nodes], "explanation": explanation}

    for node in graph.values():
        r, c = node["reference"], node["current"]
        p = graph.get(node["parent"])
        in_view = r["visibility"] != "outside" and c["visibility"] != "outside"
        if _constrained_width(node, p):
            sibling = _wrapping_sibling(node, graph.values())
            evidence = [node, p, sibling] if sibling else [node, p]
            old_lines, new_lines = p["reference"]["lines"], p["current"]["lines"]
            parent_wrap = old_lines is not None and new_lines is not None and new_lines < old_lines
            note("flex_width_constraint", evidence,
                 "The child renders narrower than its declared width in a horizontal flex parent. "
                 + ("The parent's directly measured text now occupies fewer lines. " if parent_wrap else "")
                 + ("A wider direct sibling now occupies fewer text lines. " if sibling else "")
                 + "Compare the parent and child sizing before changing the displaced content.",
                 (parent_wrap or sibling is not None, in_view, abs(_delta(node, 2))))
        if r["lines"] is not None and c["lines"] is not None and r["lines"] != c["lines"]:
            has_narrow_child = any(_constrained_width(child, node) for child in graph.values()
                                   if child["parent"] == node["id"])
            note("text_wrapping", [node], "Rendered line counts differ. Compare available inline space and text metrics.",
                 (has_narrow_child, in_view, abs(_delta(node, 3))))
        if r["numeric"] != c["numeric"] and {r["numeric"], c["numeric"]} & {"proportional", "tabular"}:
            note("numeric_glyph_spacing", [node],
                 "The computed numeric font variant differs. Compare glyph spacing at this location.",
                 (in_view, r["lines"] is not None and c["lines"] is not None))
        dy, dh = _delta(node, 1), _delta(node, 3)
        if abs(dy) >= 1 and abs(dh) >= 1 and abs(dy + dh / 2) <= 1:
            anchor = _center_anchor(node, p, record["viewport"])
            if not anchor:
                continue
            visible, resizing = _descendant_change(node, graph, dy)
            if visible:
                nodes = [node, *visible, *(n for n in resizing if n not in visible)]
                if anchor == "parent":
                    nodes.append(p)
                resizing_note = ""
                if resizing:
                    visibility = resizing[0]["current"]["visibility"]
                    resizing_note = (" A descendant outside or intersecting the viewport edge also changed height."
                                     if visibility != "inside" else " A measured descendant also changed height.")
                note("centered_container_shift", nodes,
                     ("The parent has center alignment and the container's midpoint kept its offset from the parent midpoint. "
                      if anchor == "parent" else "The container's midpoint remained at the viewport center. ")
                     + "The container's height and top edge changed. "
                     "A descendant intersecting the viewport shares the top-edge shift. Compare content heights."
                     + resizing_note,
                     (bool(resizing), abs(dy)))

    # Fallback observations still localize differences that match no explanation.
    selected = {i:graph[i] for hypothesis in hypotheses.values() for i in hypothesis["nodes"]}
    rest = [n for n in graph.values() if n["current"] != n["reference"] and n["id"] not in selected]
    rest.sort(key=lambda n: (n["current"]["visibility"] == "outside", -max(abs(_delta(n, i)) for i in range(4))))
    rows = list(selected.values()) + rest[:max(0, 8 - len(selected))]
    observations = []
    for node in rows:
        ref, cur = node["reference"], node["current"]
        fields = {key for key in ref if ref[key] != cur[key]}
        fields.update(("box", "visibility"))
        if any(h["kind"] == "flex_width_constraint" and node["id"] in h["nodes"] for h in hypotheses.values()):
            fields.update(("display", "direction", "declared_width", "shrink"))
        center = hypotheses.get("centered_container_shift")
        if center and node["id"] in center["nodes"]:
            fields.update(("display", "align", "justify", "direction"))
        observed = {k: node[k] for k in ("id", "tag", "match", "parent", "direct")}
        for side in ("reference", "current"):
            observed[side] = {k: node[side][k] for k in sorted(fields)}
        observations.append(observed)
    return {"viewport": record["viewport"], "matched": record["matched"], "ambiguous": record["ambiguous"],
            "truncated": record["truncated"], "observations": observations, "hypotheses": list(hypotheses.values())}
