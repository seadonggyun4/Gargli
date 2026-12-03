"""Chromium control semantics for a scored region. Only bounded, text-free diagnostics leave the checker."""
from collections import defaultdict
from difflib import SequenceMatcher
from urllib.parse import urlsplit, urlunsplit
import math


# Native controls and explicit widget roles. An unsupported ARIA role token is
# interpreted by Chromium (including its fallback role), never by this list.
_WIDGET_ROLES = ("button", "checkbox", "radio", "switch", "tab", "link", "textbox", "combobox",
                 "spinbutton", "slider", "searchbox", "listbox", "menuitem", "menuitemcheckbox",
                 "menuitemradio", "option", "treeitem", "scrollbar", "gridcell")
_SELECTOR = ("button,input,select,textarea,a[href],summary," +
             ",".join(f'[role~="{role}" i]' for role in _WIDGET_ROLES))
_PUBLIC_ROLES = frozenset((*_WIDGET_ROLES, "DisclosureTriangle", "toggleButton", "ColorWell",
                           "Date", "DateTime", "InputTime", "button", "generic", "none"))
_STATES = ("disabled", "checked", "expanded", "selected", "pressed", "readonly", "required",
           "multiselectable")
_MAX_NAME = 8192
_MAX_DOM_ELEMENTS = 20000


# Capture ordinals and native action capabilities in one DOM pass. Do not
# click arbitrary controls, sample typed data, or infer JS behavior from source.
_DESCRIBE = r"""(root, {selector,limit,domLimit}) => {
  const all = document.querySelectorAll(selector), rows = [];
  if (document.getElementsByTagName('*').length > domLimit) throw Error('design-dom-limit');
  const origin = root.getBoundingClientRect();
  for (let index=0; index<all.length; index++) {
    const e = all[index];
    if (!root.contains(e) || !e.checkVisibility({checkVisibilityCSS:true,checkOpacity:true}) ||
        !e.getClientRects().length) continue;
    if (rows.length >= limit) throw Error('design-control-limit');
    const tag=e.tagName, type=e.type, capabilities={};
    if (tag==='TEXTAREA' || (tag==='INPUT' && !['submit','image','button','reset'].includes(type)))
      capabilities.input_kind = tag==='TEXTAREA' ? 'multiline' : type;
    if (tag==='SELECT') capabilities.multiple = e.multiple;
    if (tag==='TEXTAREA' || (tag==='INPUT' && ['text','search','url','tel','email','password','number','date','month','week','time','datetime-local'].includes(type))) capabilities.readonly=e.readOnly;
    capabilities.tab_index = e.matches(':disabled') || e.closest('[inert]') ? -1 : Math.max(-1,e.tabIndex);
    capabilities.inert = Boolean(e.closest('[inert]'));
    if (tag==='A' && e.hasAttribute('href')) {
      capabilities.destination = e.href;
      capabilities.browsing_context = e.target || '_self';
      capabilities.download = e.hasAttribute('download');
    }
    if (tag==='BUTTON' || (tag==='INPUT' && ['button','image','submit','reset'].includes(type))) {
      const action = e.form && ['submit','image','reset'].includes(type) ? (type==='image'?'submit':type) : 'button';
      capabilities.button_action=action;
      if (action==='submit') {
        capabilities.form_method=e.hasAttribute('formmethod')?e.formMethod:e.form.method;
        capabilities.form_destination=e.hasAttribute('formaction')?e.formAction:e.form.action;
        capabilities.browsing_context=(e.hasAttribute('formtarget')?e.formTarget:e.form.target)||'_self';
      }
    }
    const box=e.getBoundingClientRect();
    rows.push({index, hiddenFromAX:Boolean(e.closest('[aria-hidden="true" i],[inert]')), identity:[e.id || '', e.getAttribute('name') || ''],
      capabilities, box:[box.x-origin.x,box.y-origin.y,box.width,box.height]});
  }
  return {rows, count:all.length};
}"""


def _route(url, aliases):
    """Apply only explicit document aliases. Query values and fragments still distinguish actions."""
    try:
        parts = urlsplit(url)
    except ValueError:
        raise ValueError("A control navigation destination could not be observed.") from None
    document = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    return (aliases.get(document, document), parts.query, parts.fragment)


def action_effect(page, selector, kind, previous_url, aliases):
    """Measure only the action already declared in the case. Never store entered text."""
    destination = _route(page.url, aliases) if page.url != previous_url else None
    observed = {"navigation": destination}
    if kind != "click":
        observed["effect"] = page.locator("css=" + selector).evaluate_all(r"""async (nodes, kind) => {
          const seen = nodes.filter(e=>e.checkVisibility({checkVisibilityCSS:true,checkOpacity:true}));
          if (seen.length !== 1) return null;
          const e = seen[0];
          if (kind === 'focus') return e.contains(document.activeElement);
          if (kind === 'hover') return e.matches(':hover');
          const actual = e.isContentEditable ? e.innerText : e.value;
          if (typeof actual !== 'string' || actual.length > 65536)
            throw Error('design-fill-observation-unavailable');
          // Only use this digest inside the comparison; receipts expose the changed axis.
          const bytes = new TextEncoder().encode(actual);
          const hash = await crypto.subtle.digest('SHA-256', bytes);
          return Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2,'0')).join('');
        }""", kind)
    return observed


def _frontend_nodes(document):
    stack = [document]
    by_id = {}
    while stack:
        node = stack.pop()
        by_id[node["nodeId"]] = node["backendNodeId"]
        stack.extend(node.get("children", ()))
    return by_id


def capture(page, region, limit, aliases):
    """Join rendered DOM slots to Chromium's computed accessible name/role by node ID."""
    options = {"selector": _SELECTOR, "limit": limit, "domLimit": _MAX_DOM_ELEMENTS}
    sample = region.evaluate(_DESCRIBE, options)
    if not sample["rows"]:
        return [], []
    session = page.context.new_cdp_session(page)
    try:
        dom = session.send("DOM.getDocument", {"depth": -1})["root"]
        ids = session.send("DOM.querySelectorAll", {"nodeId": dom["nodeId"], "selector": _SELECTOR})["nodeIds"]
        if len(ids) != sample["count"]:
            raise ValueError("The observed control sequence changed during inspection.")
        by_id = _frontend_nodes(dom)
        tree = session.send("Accessibility.getFullAXTree")["nodes"]
        ax = {node["backendDOMNodeId"]: node for node in tree if "backendDOMNodeId" in node}
        # Confirm that the sampled DOM slots still refer to the same objects.
        # Attribute/name joins based only on a count silently mis-pair replaced nodes.
        again = session.send("DOM.querySelectorAll", {"nodeId": dom["nodeId"], "selector": _SELECTOR})["nodeIds"]
        if again != ids or region.evaluate(_DESCRIBE, options) != sample:
            raise ValueError("The observed controls changed during accessibility inspection.")
        records, boxes = [], []
        for row in sample["rows"]:
            node_id = by_id.get(ids[row["index"]])
            if node_id is None:
                raise ValueError("A rendered control could not be identified in the document.")
            node = ax.get(node_id)
            if node is None and row["hiddenFromAX"]:
                node = {"ignored": True, "role": {"value": "none"}}
            if node is None:
                # aria-hidden on the control or an ancestor removes it from the AX tree.
                # Other missing nodes cannot supply a verified comparison.
                raise ValueError("Chromium did not expose accessibility evidence for a visible control.")
            role = node.get("role", {}).get("value", "")
            name = node.get("name", {}).get("value", "")
            if not isinstance(name, str) or len(name) > _MAX_NAME:
                raise ValueError("A computed accessible name exceeded the observation bounds.")
            props = {p["name"]: p["value"].get("value") for p in node.get("properties", ())}
            states = {k: props.get(k) for k in _STATES}
            states["exposed"] = not node.get("ignored", False)
            for field in ("destination", "form_destination"):
                if field in row["capabilities"]:
                    row["capabilities"][field] = _route(row["capabilities"][field], aliases)
            records.append({"role": role, "name": name, "states": states,
                            "identity": row["identity"], "capabilities": row["capabilities"]})
            boxes.append(row["box"])
        return records, boxes
    finally:
        session.detach()


def _unique_positions(rows, index):
    found = defaultdict(list)
    for pos, row in enumerate(rows):
        token = row["identity"][index]
        if token:
            found[token].append(pos)
    return {token: positions[0] for token, positions in found.items() if len(positions) == 1}


def _public_control(record, boxes, index):
    if record is None:
        return None
    role = record["role"]
    box = boxes[index]
    bounds = {}
    if len(box) == 4 and all(type(n) in (int, float) and math.isfinite(n) and abs(n) <= 1_000_000 for n in box):
        bounds = dict(zip(("x", "y", "width", "height"), (round(n, 2) for n in box)))
    return {"role": role if role in _PUBLIC_ROLES else "other", "named": bool(record["name"]), "bounds": bounds}


def _order_changes(before, after):
    changed = set()
    # A renamed id is not an interaction defect. A reversal of two shared,
    # distinct identities establishes a real ordering difference independently
    # of names, even if both controls present the same pixels and role.
    for key in (0, 1):
        left, right = _unique_positions(before, key), _unique_positions(after, key)
        shared = sorted(left.keys() & right.keys(), key=left.__getitem__)
        highest = -1
        for token in shared:
            if right[token] < highest:
                changed.add(left[token])
            highest = max(highest, right[token])
        lowest = len(after)
        for token in reversed(shared):
            if right[token] > lowest:
                changed.add(left[token])
            lowest = min(lowest, right[token])
    return changed


def _behavior(before, after):
    left, right = before["capabilities"], after["capabilities"]
    changed = []
    for key in sorted(left.keys() | right.keys()):
        if left.get(key) == right.get(key):
            continue
        # A keyboard-focusable ARIA button can implement the same action as
        # an ordinary button. A submit/reset button also has a native effect.
        if key == "button_action" and {left.get(key), right.get(key)} == {"button", None}:
            continue
        changed.append(key)
    return changed


def _alignment(before, after):
    if len(before) == len(after):
        return [(i, i) for i in range(len(before))]

    # Anchor unchanged slots around insertions/removals. A shifted control
    # should not be reported as an independently verified role swap.
    def anchor(record):
        return (record["role"], record["name"], tuple(record["states"].items()),
                tuple(sorted(record["capabilities"].items())))

    match = SequenceMatcher(None, [anchor(r) for r in before], [anchor(r) for r in after], autojunk=False)
    pairs = []
    for _, left, end_left, right, end_right in match.get_opcodes():
        common = min(end_left - left, end_right - right)
        pairs.extend((left + i, right + i) for i in range(common))
        pairs.extend((i, None) for i in range(left + common, end_left))
        pairs.extend((None, i) for i in range(right + common, end_right))
    return pairs


def _differences(reference, current, reordered):
    if reference is None or current is None:
        return {"difference": "sequence_length"}
    changes = {}
    if reordered:
        changes["difference"] = "order"
    if reference["role"] != current["role"]:
        changes["role_changed"] = True
    if reference["name"] and reference["name"] != current["name"]:
        changes["name_difference"] = ("different_nonempty_names" if current["name"]
                                      else "reference_named_current_unnamed")
    states = [key for key, val in reference["states"].items() if current["states"][key] != val]
    if states:
        changes["changed_states"] = states
    capabilities = _behavior(reference, current)
    if capabilities:
        changes["changed_capabilities"] = capabilities
    return changes


def _promotion_indices(reference_count, current, proofs):
    """Validate the browser's ordered insertions before aligning the strict controls.

    Each slot counts original controls before a paired prototype element. Only a
    complete one-to-one account of the surplus may affect the comparison.
    """
    if not proofs or len(proofs) != len(current) - reference_count:
        return set()
    indices = set()
    previous = -1
    for offset, (slot, index) in enumerate(proofs):
        if not (previous < index < len(current) and 0 <= slot <= reference_count and index - offset == slot):
            return set()
        record = current[index]
        if (record["role"] not in {"button", "toggleButton"} or not record["name"]
                or not record["states"].get("exposed") or record["states"].get("disabled")
                or record["states"].get("pressed") not in ("true", "false", True, False)
                or record["capabilities"].get("tab_index") != 0):
            return set()
        indices.add(index)
        previous = index
    return indices


def compare(reference, current, reference_boxes, current_boxes, *, actions, reference_effects, current_effects,
            verified_promotions=()):
    """Compare established controls strictly and account for independently exercised toggle buttons."""
    promoted = _promotion_indices(len(reference), current, verified_promotions)
    current_indices = [index for index in range(len(current)) if index not in promoted]
    retained = [current[index] for index in current_indices]
    reordered = _order_changes(reference, retained)
    examples = []
    additions = []
    mismatch_count = 0
    for left, retained_index in _alignment(reference, retained):
        right = current_indices[retained_index] if retained_index is not None else None
        before = reference[left] if left is not None else None
        after = current[right] if right is not None else None
        position = (left if left is not None else right) + 1
        differences = _differences(before, after, left in reordered)
        if not differences:
            if not before["name"] and after["name"]:
                additions.append(position)
            continue
        mismatch_count += 1
        if len(examples) < 4:
            detail = {"position": position, "reference": _public_control(before, reference_boxes, left),
                      "current": _public_control(after, current_boxes, right), **differences}
            if before is not None and after is not None:
                detail.setdefault("role_changed", False)
                detail.setdefault("changed_states", [])
            examples.append(detail)

    effect_differences = []
    for index, (before, after) in enumerate(zip(reference_effects, current_effects, strict=True)):
        fields = [key for key in before if after[key] != before[key]]
        if fields:
            effect_differences.append({"action": index + 1, "kind": actions[index]["kind"], "changed": fields})
    result = {
        "match": not mismatch_count and not effect_differences,
        "reference_count": len(reference), "current_count": len(current),
        "name_additions": {"count": len(additions), "positions": additions[:8]},
        "mismatch_count": mismatch_count, "evidence_scope": "ordered_accessible_controls_and_native_capabilities",
        "declared_actions_observed": len(actions),
    }
    if promoted:
        result["verified_toggle_buttons"] = {
            "count": len(promoted),
            "positions": [index + 1 for index in sorted(promoted)[:8]],
            "evidence": "reference_pointer_and_product_pointer_enter_space",
        }
    if effect_differences:
        result["declared_action_mismatches"] = effect_differences
    if examples:
        result.update(first_differing_position=examples[0], examples=examples)
    return result
