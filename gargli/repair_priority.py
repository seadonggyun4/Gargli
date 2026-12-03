"""Choose the next product repair from settled observations, independently of scoring."""

from collections import defaultdict
import json

from .adapters import CHECKER_FAULT_CODES


def _measurements(row):
    visual = row.get("visual_evidence") or {}
    axes = visual.get("repair_axes") or {}
    pixels = axes.get("pixels", {}).get("within_tolerance")
    threshold = visual.get("threshold") or {}
    if pixels is None and threshold.get("metric") == "changed_fraction":
        if "observed" in threshold and "maximum" in threshold:
            pixels = threshold["observed"] <= threshold["maximum"]
    return {"controls": visual.get("controls_match"), "geometry": visual.get("geometry_within_tolerance"),
            "pixels": pixels}


def _control_shape(example):
    differences = {k: v for k, v in example.items() if k not in {"position", "reference", "current"}}
    return (json.dumps(differences, sort_keys=True), (example.get("reference") or {}).get("role"),
            (example.get("current") or {}).get("role"))


def _witness(row, axis):
    """Only group observations when their measured mismatch agrees on a retained page."""
    visual = row.get("visual_evidence") or {}
    page = visual.get("reference_page")
    if not page:
        return None
    measures = visual["repair_axes"]
    if axis == "controls":
        controls = measures.get("controls") or {}
        samples = tuple(_control_shape(e) for e in controls.get("examples", ()))
        actions = json.dumps(controls.get("declared_action_mismatches", ()), sort_keys=True)
        if samples and "current_count" in controls and "reference_count" in controls:
            return (page, axis, controls["current_count"] - controls["reference_count"],
                    controls.get("mismatch_count"), samples, actions)
    if axis == "geometry":
        differences = measures.get("geometry", {}).get("current_minus_reference_px")
        if differences:
            return (page, axis, tuple(sorted(differences.items())))
    if axis == "pixels":
        differences = visual.get("style_differences", ())
        if differences:
            return (page, axis, tuple(tuple(d[k] for k in ("landmark", "property", "reference", "current"))
                                      for d in differences[:2]))
    return None


def _evidence(row, axis):
    visual = row.get("visual_evidence") or {}
    measures = visual.get("repair_axes") or {}
    if axis == "controls":
        controls = measures.get(axis, {})
        evidence = {k: controls[k] for k in ("reference_count", "current_count", "mismatch_count",
                    "first_differing_position", "declared_actions_observed") if k in controls}
        evidence["permitted_name_additions"] = (controls.get("name_additions") or {}).get("count", 0)
        if controls.get("declared_action_mismatches"):
            evidence["declared_action_mismatch"] = controls["declared_action_mismatches"][0]
        if controls.get("promotion_diagnostics"):
            evidence["toggle_observations"] = controls["promotion_diagnostics"][:3]
        return evidence
    if axis == "geometry":
        return measures.get(axis, {})
    if axis == "pixels":
        evidence = {"threshold": visual.get("threshold"), "patches": visual.get("patches", [])[:2]}
        if visual.get("style_differences"):
            evidence["computed_style_sample"] = visual["style_differences"][:2]
        return evidence
    return {k: row[k] for k in ("checker", "case", "code", "observed") if k in row}


_ACTIONS = {
    "controls": (
        "Compare the first differing position with the reference interaction and the product DOM. "
        "Trace duplicate controls, order, role and declared actions to their shared component. Keep permitted "
        "name additions, necessary semantics, keyboard and pointer access, and passing behaviors. If an "
        "accessible implementation and the measured reference sequence conflict, record the specific "
        "unresolved difference and address another measured blocker. Never strip accessibility to match a count.",
        "The same retained case reports a matching control sequence and declared actions."),
    "geometry": (
        "Locate the reported bounds or extent differences, then inspect the owning layout and shared "
        "ancestors in the reference and product. Preserve passing axes and interaction behavior.",
        "The reported geometry falls within the existing case tolerance."),
    "pixels": (
        "Inspect the reference, current and difference regions at the measured locations. Trace a visible "
        "difference to product styles or content and verify the same retained case.",
        "The same case meets its registered pixel threshold."),
    "behavior": (
        "Trace the failed checker's expected behavior and actual observation to the product path it exercised.",
        "The same registered checker returns PASS for this item."),
}


def select(result, *, lost=(), previous_result=None):
    """Return one advisory target. No score, repair budget or recorded observation changes."""
    if result.get("issue") or result.get("verdict") != "CHANGES_REQUIRED":
        return None
    rows = result.get("items", [])
    if any(r.get("code") in CHECKER_FAULT_CODES for r in rows):
        return None
    required = set((result.get("design_scope") or {}).get("required_items", ()))
    progress = result.get("progress") or {}
    repair = (progress.get("design_repair") or {}).get("axes") or {}
    regressed = set(progress.get("regressed_items", ()))
    prior = {r["id"]: r for r in (previous_result or {}).get("items", ())} if not (previous_result or {}).get("issue") else {}
    candidates = []
    groups = defaultdict(list)
    for row in rows:
        if row.get("status") != "FAIL":
            continue
        item = row["id"]
        visual = row.get("visual_evidence") or {}
        if row.get("checker") == "gargli-design":
            if (item not in required or row.get("code") != "DESIGN_MISMATCH" or not visual.get("repair_axes")
                    or not visual.get("reference_sha256") or not visual.get("current_sha256")):
                continue
            observed = _measurements(row)
            # Historical partial records can still be inspected in focus_items.
            if not all(isinstance(state, bool) for state in observed.values()):
                continue
        else:
            threshold = visual.get("threshold") or {}
            measured_failure = (isinstance(threshold.get("observed"), (float, int))
                                and isinstance(threshold.get("maximum"), (float, int))
                                and threshold["observed"] > threshold["maximum"])
            observed = {"pixels" if measured_failure else "behavior": False}
        remaining = [axis for axis, passed in observed.items() if not passed]
        before = prior.get(item, {})
        for axis in remaining:
            candidate = {"item": item, "axis": axis, "row": row, "remaining": remaining,
                         "satisfied": [a for a, passed in observed.items() if passed]}
            if (row.get("checker") == "gargli-design" and before.get("case") == row.get("case") and before.get("checker") == row.get("checker")
                    and (before.get("visual_evidence") or {}).get("reference_sha256") == visual.get("reference_sha256")):
                old = _measurements(before)
                if isinstance(old[axis], bool):
                    candidate["previous"] = "new_failure" if old[axis] else "still_failing"
            signature = _witness(row, axis) if row.get("checker") == "gargli-design" else None
            key = signature or (item, axis)
            candidate["group"] = key
            groups[key].append(candidate)
            candidates.append(candidate)
    if not candidates:
        return None
    lost = set(lost) | {item for item, row in prior.items() if row.get("status") == "PASS"}
    # A group may contain other axes or different product implementations. This counts
    # observed single-axis cases only; the next submission decides actual recoveries.
    for members in groups.values():
        sole = sum(len(member["remaining"]) == 1 for member in members)
        for member in members:
            member["sole"] = sole

    def live_regression(candidate):
        item, axis = candidate["item"], candidate["axis"]
        if item not in regressed:
            return False
        return candidate["row"].get("checker") != "gargli-design" or axis in repair.get(item, ())

    def rank(c):
        return (c["item"] in lost, live_regression(c), c["sole"], len(c["remaining"]) == 1,
                len(groups[c["group"]]), c.get("previous") == "new_failure")

    candidates.sort(key=rank, reverse=True)  # Registered order breaks exact ties.
    choice = candidates[0]
    item, axis = choice["item"], choice["axis"]
    ids = [c["item"] for c in groups[choice["group"]]]
    action, close = _ACTIONS[axis]
    if item in lost:
        reason = "Restore a previously passing case first."
    elif live_regression(choice):
        reason = "The progress comparison identifies a regression on a case that still fails."
    elif choice["sole"]:
        reason = f"This axis is the only measured blocker in {choice['sole']} case(s) in this group."
    else:
        reason = f"This blocker was measured in {len(ids)} case(s); additional axes still need work."
    plan = {"item": item, "axis": axis, "remaining_axes": choice["remaining"], "satisfied_axes": choice["satisfied"],
            "single_axis_cases": choice["sole"], "related_items": [i for i in ids if i != item][:8],
            "observed_group_size": len(ids), "action": action, "close_when": close,
            "reason": reason, "evidence": _evidence(choice["row"], axis)}
    if "previous" in choice:
        plan["previous_comparable_axis"] = choice["previous"]
    other = next((c for c in candidates if c["group"] != choice["group"] and c["item"] not in ids), None)
    if other:
        plan["next_independent_blocker"] = {"item": other["item"], "axis": other["axis"]}
    return plan
