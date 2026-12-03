"""Optional CSS measurements for matched, visible landmarks inside a retained design region."""
import math
import re


# Read fixed CSS properties only. No classes, IDs, text, form values, URLs,
# accessible names or author-defined font-family/custom-property strings.
_LENGTH = re.compile(r"-?\d+(?:\.\d+)?px\Z")
_COLOR = re.compile(r"rgba?\([0-9.,%\s/]+\)\Z")
_ENUMS = {
    "display": {"none", "contents", "block", "inline", "inline-block", "flex", "inline-flex",
                "grid", "inline-grid", "table", "inline-table", "table-cell", "list-item", "flow-root"},
    "flex-direction": {"row", "row-reverse", "column", "column-reverse"},
    "align-items": {"normal", "stretch", "start", "end", "center", "flex-start", "flex-end", "baseline"},
    "justify-content": {"normal", "start", "end", "center", "flex-start", "flex-end", "space-between",
                        "space-around", "space-evenly", "stretch"},
    "text-align": {"left", "right", "center", "justify", "start", "end", "match-parent"},
}
_PROPERTIES = (
    "font-size", "font-weight", "line-height", "letter-spacing", "color", "background-color",
    "display", "flex-direction", "align-items", "justify-content", "text-align",
    "padding-top", "padding-right", "padding-bottom", "padding-left", "row-gap", "column-gap",
    "offset-left", "offset-top", "box-width", "box-height",
)
_BOX = {"offset-left", "offset-top", "box-width", "box-height"}
_ROLES = {"selected region", "main", "banner", "navigation", "dialog", "form", "table",
          "tablist", "button", *(f"heading-{n}" for n in range(1, 7))}
_OWNERS = {"region", "main", "banner", "dialog", "form", "navigation", "table"}


_PROBE = """(root, properties) => {
  const roles = new Set(['main','banner','navigation','dialog','form','table','tablist','button']);
  const owners = new Set(['main','banner','dialog','form','navigation','table']);
  const native = {MAIN:'main',NAV:'navigation',DIALOG:'dialog',FORM:'form',TABLE:'table',BUTTON:'button'};
  function kind(e) {
    const role = e.getAttribute('role');
    if (role && roles.has(role)) return role;
    if (role === 'heading') {
      const level = e.getAttribute('aria-level');
      return /^[1-6]$/.test(level || '') ? 'heading-' + level : null;
    }
    if (role) return null;
    if (/^H[1-6]$/.test(e.tagName)) return 'heading-' + e.tagName[1];
    return native[e.tagName] || null;
  }
  function owner(e) {
    for (let parent=e.parentElement; parent && root.contains(parent); parent=parent.parentElement) {
      const role = kind(parent);
      if (owners.has(role)) return role;
      if (parent === root) break;
    }
    return 'region';
  }
  const rootBox = root.getBoundingClientRect();
  function inRegion(e) {
    const b = e.getBoundingClientRect();
    let left = Math.max(b.left, rootBox.left), top = Math.max(b.top, rootBox.top);
    let right = Math.min(b.right, rootBox.right), bottom = Math.min(b.bottom, rootBox.bottom);
    for (let parent=e.parentElement; parent && parent!==root; parent=parent.parentElement) {
      const style = getComputedStyle(parent), clip = parent.getBoundingClientRect();
      if (style.overflowX !== 'visible') { left=Math.max(left,clip.left); right=Math.min(right,clip.right); }
      if (style.overflowY !== 'visible') { top=Math.max(top,clip.top); bottom=Math.min(bottom,clip.bottom); }
    }
    return left < right && top < bottom;
  }
  const candidates = new Map([['selected region',{element:root, owner:'region'}]]);
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
  let count=0;
  for (let e=walker.nextNode(); e; e=walker.nextNode()) {
    // If the search was incomplete, a later duplicate could make any match ambiguous.
    if (++count > 4096) return [];
    const role = kind(e);
    if (!role || !e.checkVisibility({checkVisibilityCSS:true,checkOpacity:true})
        || !e.getClientRects().length || !inRegion(e)) continue;
    if (candidates.has(role)) candidates.set(role, null);
    else candidates.set(role, {element:e, owner:owner(e)});
  }
  const out=[];
  for (const [role,candidate] of candidates) {
    if (!candidate) continue;
    const {element,owner} = candidate;
    const style = getComputedStyle(element), b = element.getBoundingClientRect();
    const measured = {};
    for (const prop of properties) measured[prop] = style.getPropertyValue(prop);
    const offsets = {'offset-left': b.x-rootBox.x, 'offset-top': b.y-rootBox.y,
                     'box-width': b.width, 'box-height': b.height};
    for (const [prop,v] of Object.entries(offsets))
      measured[prop] = (Math.round(v*100)/100) + 'px';
    out.push({role,owner,measured});
  }
  return out;
}"""


def _valid(property_name, value):
    if not isinstance(value, str) or len(value) > 64:
        return False
    if property_name in _ENUMS:
        return value in _ENUMS[property_name]
    if property_name in {"color", "background-color"}:
        return bool(_COLOR.fullmatch(value))
    if property_name == "font-weight":
        return bool(re.fullmatch(r"\d{1,4}(?:\.\d{1,3})?", value)) and 1 <= float(value) <= 1000
    if property_name in {"line-height", "letter-spacing", "row-gap", "column-gap"} and value == "normal":
        return True
    return bool(_LENGTH.fullmatch(value)) and abs(float(value[:-2])) <= 100000


def collect(locator):
    """Read optional evidence without changing the verdict if the sampling step is unavailable."""
    from playwright.sync_api import Error
    try:
        records = locator.evaluate(_PROBE, [p for p in _PROPERTIES if p not in _BOX])
    except Error:
        return {}
    if not isinstance(records, list) or len(records) > len(_ROLES):
        return {}
    samples = {}
    for row in records:
        if not isinstance(row, dict):
            return {}
        role, owner, values = row.get("role"), row.get("owner"), row.get("measured")
        if not isinstance(role, str) or role not in _ROLES or not isinstance(owner, str) or owner not in _OWNERS:
            return {}
        if role in samples or not isinstance(values, dict):
            return {}
        samples[role] = {"owner": owner, "css": {p: values[p] for p in _PROPERTIES
                                                  if p in values and _valid(p, values[p])}}
    return samples


def differences(reference, current):
    """Return bounded style/position observations, without scoring or guessing a cause."""
    by_landmark = []
    for role, before in reference.items():
        after = current.get(role)
        if not after or before["owner"] != after["owner"]:
            continue
        deltas = []
        for prop in _PROPERTIES:
            a, b = before["css"].get(prop), after["css"].get(prop)
            if a is None or b is None or a == b:
                continue
            # Keep the comparison's strict score elsewhere. Avoid spending the
            # repair message on tiny geometry rounding differences.
            if prop in _BOX and math.isclose(float(a[:-2]), float(b[:-2]), abs_tol=.75):
                continue
            deltas.append({"landmark": role, "property": prop, "reference": a, "current": b})
        if deltas:
            by_landmark.append(deltas)
    # Share the small payload across different landmarks before returning
    # more than one difference for the same element.
    selected, seen = [], set()
    for idx in range(max((len(ds) for ds in by_landmark), default=0)):
        for ds in by_landmark:
            if idx >= len(ds):
                continue
            change = ds[idx]
            key = (change["property"], change["reference"], change["current"])
            if key in seen:
                continue
            selected.append(change)
            seen.add(key)
            if len(selected) == 6:
                return selected
    return selected
