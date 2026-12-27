"""Frozen two-sided form workflows and independent scoring of Chromium observations."""
import math
import re

from . import inputs

_FIELDS = {"textbox", "combobox", "spinbutton"}
_BUTTONS = {"button", "toggleButton"}
_ROLES = _FIELDS | _BUTTONS | {"link"}
_KEYS = {"Enter", "Space", "Escape", "ArrowUp", "ArrowDown", "Home", "End", "Backspace", "Delete"}
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_SHA = re.compile(r"[0-9a-f]{64}")


def _identifier(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError("A bounded form identifier is required.")
    return value


def _text(value, *, nonempty=False):
    if (not isinstance(value, str) or len(value) > 512 or "\x00" in value
            or nonempty and not value.strip()):
        raise ValueError("A bounded, exact form string is required.")
    return value


def _digest(value):
    return isinstance(value, str) and bool(_SHA.fullmatch(value))


def value_digest(value):
    """Hash the actual typed JSON value. Null, an empty string and false remain distinct."""
    return inputs.digest(value)


def binding_digest(row, side, binding):
    if (side not in ("reference", "target") or not isinstance(binding, dict)
            or binding.get("parent_id") != row["parent"] or binding.get("case_id") != row["case"]
            or not _digest(binding.get("nonce"))):
        raise ValueError("Missing the reviewed form's screen, parent or fresh invocation.")
    return inputs.digest(["reviewed-form-v1", binding, inputs.digest(row), side])


def _observation_value(prop, value):
    if prop in ("value", "text"):
        _text(value)
    elif prop in ("pressed", "checked", "visible"):
        if type(value) is not bool:
            raise ValueError("A form state must be an exact boolean.")
    elif prop == "count":
        if type(value) is not int or not 0 <= value <= 256:
            raise ValueError("Form result count outside its bound.")
    elif prop == "texts":
        if not isinstance(value, list) or len(value) > 256:
            raise ValueError("A form list requires its complete bounded order.")
        for item in value:
            _text(item)
    else:
        raise ValueError("Unsupported form observation.")


def _controls(spec, side):
    controls = spec["controls"]
    if not isinstance(controls, list) or not 1 <= len(controls) <= 48:
        raise ValueError("A reviewed form requires 1–48 controls.")
    ids, selectors, positions = {}, set(), set()
    for control in controls:
        inputs.fields(control, ("id", "selector", "position", "role", "name", "visible_text",
                                "placeholder", "value", "disabled", "tabbable", "pressed", "parent"), ("sibling",))
        key = _identifier(control["id"])
        selector = _text(control["selector"], nonempty=True)
        position, role = control["position"], control["role"]
        if (key in ids or selector in selectors or type(position) is not int or not 1 <= position <= 512
                or position in positions or not isinstance(role, str) or role not in _ROLES):
            raise ValueError("Form controls require distinct selectors, widget positions and supported roles.")
        for field in ("name", "visible_text"):
            _text(control[field])
        for field in ("placeholder", "value"):
            if control[field] is not None:
                _text(control[field])
        if role in _FIELDS and control["value"] is None:
            raise ValueError("A form field requires an exact initial value.")
        if control["pressed"] is not None and (type(control["pressed"]) is not bool or role not in _BUTTONS):
            raise ValueError("Only a reviewed toggle can declare a pressed state.")
        if type(control["disabled"]) is not bool or type(control["tabbable"]) is not bool:
            raise ValueError("Focus and disabled expectations must be booleans.")
        if control["disabled"] and control["tabbable"]:
            raise ValueError("A disabled form control must be out of the Tab order.")
        if side == "target" and not control["disabled"] and not control["tabbable"]:
            raise ValueError("An enabled product control requires actual keyboard reachability.")
        if control["parent"] is not None:
            _identifier(control["parent"])
        ids[key] = control
        selectors.add(selector)
        positions.add(position)
    for control in controls:
        if "sibling" in control:
            sibling = ids.get(_identifier(control["sibling"]))
            if (sibling is None or sibling["id"] == control["id"] or sibling["role"] not in _BUTTONS
                    or control["role"] not in _BUTTONS | {"link"} or control["parent"] is not None
                    or sibling["parent"] is not None):
                raise ValueError("A reviewed sibling action needs its distinct toggle in the same container.")
        if control["parent"] is None:
            continue
        owner = ids.get(control["parent"])
        if (owner is None or owner["parent"] is not None or owner["role"] not in _BUTTONS
                or control["role"] not in _BUTTONS | {"link"} or owner["position"] >= control["position"]):
            raise ValueError("A nested action requires its preceding, independently reviewed toggle.")
    return ids


def _steps(spec, controls, side):
    steps = spec["steps"]
    if not isinstance(steps, list) or len(steps) > 64:
        raise ValueError("A form supports at most 64 bounded actions.")
    exercised = set()
    for step in steps:
        inputs.fields(step, ("control", "action", "expect"), ("text", "key"))
        key = _identifier(step["control"])
        control, action = controls.get(key), step["action"]
        if control is None or control["disabled"] or action not in ("click", "press", "fill"):
            raise ValueError("A form action requires a registered enabled control.")
        if action == "press":
            if (not control["tabbable"] or "text" in step or step.get("key") not in _KEYS
                    or control["role"] in _BUTTONS | {"link"} and step["key"] not in {"Space", "Enter"}):
                raise ValueError("An activation requires a supported key on a Tab-reachable control.")
        elif action == "fill":
            if (control["role"] not in _FIELDS or not control["tabbable"] or "key" in step
                    or not _text(step.get("text"), nonempty=True)):
                raise ValueError("Keyboard editing requires a reviewed editable field and exact input.")
        elif "text" in step or "key" in step:
            raise ValueError("Pointer activation has no keyboard payload.")
        if side == "reference" or action != "click":
            exercised.add(key)
        expected = step["expect"]
        if not isinstance(expected, list) or not 1 <= len(expected) <= 12:
            raise ValueError("A form action requires 1–12 measured outcomes.")
        seen, changed = set(), False
        for outcome in expected:
            inputs.fields(outcome, ("selector", "property", "before", "after"))
            selector = _text(outcome["selector"], nonempty=True)
            prop = _text(outcome["property"], nonempty=True)
            if (selector, prop) in seen:
                raise ValueError("An action cannot repeat the same outcome.")
            for phase in ("before", "after"):
                _observation_value(prop, outcome[phase])
            seen.add((selector, prop))
            changed |= outcome["before"] != outcome["after"]
        if not changed:
            raise ValueError("At least one independently expected outcome must change for every input.")
    if exercised != {k for k, c in controls.items() if not c["disabled"]}:
        raise ValueError("Every enabled control needs observed input. Product controls require keyboard input.")


def validate(row):
    """Validate a form and restrict the role differences that its proof may project."""
    inputs.fields(row, ("id", "parent", "case", "reference_sha256", "reference", "target"))
    for field in ("id", "case", "parent"):
        _identifier(row[field])
    if not _digest(row["reference_sha256"]):
        raise ValueError("A reviewed form requires an exact reference source digest.")
    sides = []
    for side in ("reference", "target"):
        spec = row[side]
        inputs.fields(spec, ("controls", "steps"), ("tab_order",))
        controls = _controls(spec, side)
        if "tab_order" in spec:
            tab_order = spec["tab_order"]
            eligible = {c["id"] for c in controls.values() if c["tabbable"]}
            if (not isinstance(tab_order, list) or len(tab_order) != len(eligible)
                    or not all(isinstance(key, str) for key in tab_order)
                    or set(tab_order) != eligible):
                raise ValueError("Tab order must contain each reviewed reachable control exactly once.")
        _steps(spec, controls, side)
        sides.append(controls)
    left, right = sides
    if list(left) != list(right):
        raise ValueError("Every projected form slot must be identified in order on both sides.")
    for key, original in left.items():
        product = right[key]
        a, b = original["role"], product["role"]
        if original["parent"] != product["parent"] and (
                original["parent"] is None or product["parent"] is not None
                or product.get("sibling") != original["parent"]):
            raise ValueError("A nested reference action can become only its registered product toggle's sibling.")
        if a == b or a == "textbox" and b in {"spinbutton", "combobox"} or a in _BUTTONS and b in _BUTTONS:
            continue
        if a == "link" and b in _BUTTONS and original["parent"] and product["parent"] is None:
            continue
        raise ValueError("This pair of roles has no reviewed form equivalence.")


def _valid_bounds(bounds):
    return (isinstance(bounds, list) and len(bounds) == 4
            and all(type(n) in (float, int) and math.isfinite(n) and abs(n) <= 1_000_000 for n in bounds)
            and min(bounds[2:]) > 0)


def initial_errors(spec_side, samples, controls, boxes, tab_order):
    """Check observed AX slots against the native frame before exercising any form action."""
    wanted = spec_side["controls"]
    if (not isinstance(samples, list) or len(samples) != len(wanted)
            or len(controls) != len(boxes)):
        raise ValueError("Missing or ambiguous initial form evidence.")
    errors = []
    seen = set()
    control_ids = {node["id"] for node in wanted}
    for frozen, sample in zip(wanted, samples, strict=True):
        inputs.fields(sample, ("id", "position", "role", "name_sha256", "visible_text_sha256",
                               "placeholder_sha256", "value_sha256", "disabled", "tabbable", "pressed",
                               "parent", "bounds", *(("sibling",) if "sibling" in frozen else ())))
        pos = sample["position"]
        if (sample["id"] != frozen["id"] or type(pos) is not int or not 1 <= pos <= len(controls)
                or pos in seen or not _valid_bounds(sample["bounds"])
                or type(sample["disabled"]) is not bool or type(sample["tabbable"]) is not bool
                or sample["pressed"] is not None and type(sample["pressed"]) is not bool
                or not isinstance(sample["role"], str) or not 1 <= len(sample["role"]) <= 64):
            raise ValueError("Invalid or duplicated form evidence.")
        seen.add(pos)
        if sample["parent"] is not None and (
                _identifier(sample["parent"]) not in control_ids or sample["parent"] == frozen["id"]):
            raise ValueError("The observed parent is not another registered form control.")
        if "sibling" in frozen and sample["sibling"] not in (None, frozen["sibling"]):
            raise ValueError("A sibling relationship was reported for an unrelated widget.")
        native = controls[pos-1]
        if (sample["bounds"] != boxes[pos-1] or sample["role"] != native["role"]
                or value_digest(native["name"]) != sample["name_sha256"]
                or sample["disabled"] != (native["states"].get("disabled") in (True, "true"))):
            raise ValueError("The reviewed form data does not belong to its visible Chromium widget.")
        if not native["states"]["exposed"]:
            errors.append(frozen["id"] + ".exposed")
        ax_pressed = native["states"].get("pressed")
        if ax_pressed not in (None, "false", "true", False, True):
            errors.append(frozen["id"] + ".pressed")
        elif sample["pressed"] != (ax_pressed in (True, "true") if ax_pressed is not None else None):
            raise ValueError("The pressed observation does not belong to the captured accessibility state.")
        for prop in ("name", "visible_text", "placeholder", "value"):
            measured = sample[prop + "_sha256"]
            if not _digest(measured):
                raise ValueError("Missing typed form value fingerprint.")
            if measured != value_digest(frozen[prop]):
                errors.append(frozen["id"] + "." + prop)
        for prop in ("position", "role", "disabled", "tabbable", "pressed", "parent",
                     *(("sibling",) if "sibling" in frozen else ())):
            if frozen[prop] != sample[prop]:
                errors.append(frozen["id"] + "." + prop)
    reached = {node["id"] for node in samples if node["tabbable"]}
    if (not isinstance(tab_order, list) or len(tab_order) != len(reached)
            or not all(isinstance(key, str) for key in tab_order) or set(tab_order) != reached):
        raise ValueError("Missing, duplicated or unregistered keyboard traversal evidence.")
    expected = spec_side.get("tab_order", [node["id"] for node in wanted if node["tabbable"]])
    if tab_order != expected:
        errors.append("tab_order")
    return errors


def score(row, side, sample, frame, binding):
    """Re-score one complete trusted observation. Return differences, or reject absent evidence."""
    inputs.fields(sample, ("id", "binding_sha256", "controls", "tab_order", "steps"))
    if sample["id"] != row["id"] or sample["binding_sha256"] != binding_digest(row, side, binding):
        raise ValueError("The form observation belongs to a different side, source, run or case.")
    errors = initial_errors(row[side], sample["controls"], frame.controls, frame.control_boxes, sample["tab_order"])
    steps, actual = row[side]["steps"], sample["steps"]
    if not isinstance(actual, list) or len(actual) > len(steps) or errors and actual:
        raise ValueError("Unexpected actions after an initial form mismatch.")
    if errors:
        return errors
    for i, step in enumerate(steps):
        if i >= len(actual):
            raise ValueError("A required form action was not observed.")
        record = actual[i]
        inputs.fields(record, ("control", "action", "trusted", "at_control", "focused", "key", "text_sha256",
                               "before", "after"))
        if (record["control"] != step["control"] or record["action"] != step["action"]
                or any(type(record[k]) is not bool for k in ("trusted", "at_control", "focused"))):
            raise ValueError("Unexpected or reordered form input.")
        def check_values(phase):
            values = record[phase]
            if (not isinstance(values, list) or len(values) != len(step["expect"])
                    or not all(_digest(v) for v in values)):
                raise ValueError("A required form outcome was not observed.")
            return [f"step-{i+1}.{phase}-{j+1}" for j, (v, expected) in enumerate(zip(values, step["expect"], strict=True))
                    if v != value_digest(expected[phase])]
        errors.extend(check_values("before"))
        if record["after"] is None:
            if (not errors or any(record[k] for k in ("trusted", "at_control", "focused"))
                    or record["key"] is not None or record["text_sha256"] is not None):
                raise ValueError("A missing form result does not establish a measured failure.")
        else:
            if record["key"] is not None and not isinstance(record["key"], str):
                raise ValueError("Invalid observed key.")
            if record["text_sha256"] is not None and not _digest(record["text_sha256"]):
                raise ValueError("Invalid observed keyboard edit.")
            if not record["trusted"] or not record["at_control"]:
                errors.append(f"step-{i+1}.input_target")
            if step["action"] != "click" and not record["focused"]:
                errors.append(f"step-{i+1}.keyboard_focus")
            if record["key"] != step.get("key"):
                errors.append(f"step-{i+1}.key")
            expected_text = value_digest(step["text"]) if "text" in step else None
            if record["text_sha256"] != expected_text:
                errors.append(f"step-{i+1}.typed_text")
            errors.extend(check_values("after"))
        if errors:
            if len(actual) != i+1:
                raise ValueError("Further input after a failed form step is not a reviewed observation.")
            return errors
    return []
