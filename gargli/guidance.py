"""Present one observed run and its comparison to the active coding agent."""

import base64
from decimal import Decimal
import math

from . import layout, png, repair_priority
from .adapters import CHECKER_FAULT_CODES


def _run_ref(run):
    return {"run_id": run["run_id"], "attempt": run["attempt"], "snapshot": run["input_digest"]}


def _deltas(old, new):
    changes = {}
    for name, current in new.get("progress_metrics", {}).items():
        prior = old.get("progress_metrics", {}).get(name)
        if not prior or any(current[k] != prior[k] for k in ("direction", "min_delta")):
            continue
        delta = Decimal(str(current["value"])) - Decimal(str(prior["value"]))
        numeric = float(delta)
        change = {"reference": prior["value"], "current": current["value"],
                  "change": numeric if math.isfinite(numeric) else None,
                  "direction": current["direction"], "min_delta": current["min_delta"]}
        if change["change"] is None:
            # Subtracting two valid binary64 values can exceed the JSON number range.
            change["change_decimal"] = str(delta)
        changes[name] = change
    return changes


def _thumbnail_change(old, new):
    # These are full-viewport thumbnails. Their coordinates describe only the
    # downsampled images; absent changes at this resolution prove nothing.
    before = old.get("previews", {}).get("current")
    after = new.get("previews", {}).get("current")
    if not before or not after or before["sha256"] == after["sha256"]:
        return None
    size = {axis: after[axis] for axis in ("width", "height")}
    if any(before[k] != size[k] for k in size):
        return None
    images = [png.parse(base64.b64decode(record["body"], validate=True), size)
              for record in (after, before)]
    diff = png.ComparisonBudget().compare(*images)
    if diff["changed_pixels"]:
        return {"units": "thumbnail_pixels", "resolution": size, "bbox": diff["bbox"],
                "patches": diff["patches"], "changed_pixels": diff["changed_pixels"]}
    return None


def _unchanged_renders(run, previous, failed):
    """Compare exact scored images in successive, settled submissions of the same contract."""
    if (not previous or previous["state"] != "FINISHED" or previous["attempt"] + 1 != run["attempt"]
            or previous["lineage"] != run["lineage"] or previous["contract_digest"] != run["contract_digest"]
            or previous["input_digest"] == run["input_digest"] or not previous.get("result")
            or previous["result"].get("issue") or previous["result"]["verdict"] != "CHANGES_REQUIRED"):
        return []
    prior = {row["id"]: row for row in previous["result"]["items"] if row["status"] == "FAIL"}
    fields = ("version", "viewport", "case_id", "state_sha256", "basis_sha256", "reference_sha256", "current_sha256")
    identical = []
    for row in failed:
        other = prior.get(row["id"])
        if (row["status"] != "FAIL" or not other or (row["checker"], row["case"]) != (other["checker"], other["case"])):
            continue
        now, then = row.get("layout_evidence") or {}, other.get("layout_evidence") or {}
        if now.get("source") == then.get("source") == "checker" and all(
                now.get(k) is not None and now[k] == then.get(k) for k in fields):
            identical.append(row["id"])
    return identical


def _shared_design_styles(rows, required):
    """Summarize computed differences reproduced on multiple distinct retained pages."""
    groups = {}
    regions = {}
    for row in rows:
        if (row["id"] not in required or row.get("checker") != "gargli-design"
                or row["status"] != "FAIL" or row.get("code") != "DESIGN_MISMATCH"):
            continue
        basis = row["basis"]
        visual = row.get("visual_evidence", {})
        page = visual.get("reference_page")
        if not page:
            # Older runs stored only the formatted source and selector.
            if basis.count(" · ") != 1:
                continue
            page = basis.partition(" · ")[0]
        for measured in visual.get("style_differences", []):
            key = tuple(measured[k] for k in ("landmark", "property", "reference", "current"))
            groups.setdefault(key, {}).setdefault(page, {"item": row["id"], "basis": basis})
            regions.setdefault(key, set()).add(basis)
    summaries = []
    # Body, main, viewports and states from one page share the same implementation.
    for key, bases in sorted(groups.items(), key=lambda entry: -len(entry[1])):
        if len(bases) < 2 or len(summaries) == 5:
            break
        summaries.append({
            "landmark": key[0], "property": key[1], "reference": key[2], "current": key[3],
            "distinct_reference_pages": len(bases), "distinct_reference_regions": len(regions[key]),
            "examples": list(bases.values())[:3],
        })
    return summaries


def _overlaps(box, patch):
    return (box["x"] < patch["x"] + patch["width"] and patch["x"] < box["x"] + box["width"]
            and box["y"] < patch["y"] + patch["height"] and patch["y"] < box["y"] + box["height"])


def replayed_layout(geometry):
    """Present the two hash-bound samples side by side; ordinal matches are descriptive only."""
    before, after = geometry["reference"], geometry["current"]
    rc, cc = before["controls"], after["controls"]
    roles = [{"role": role, "reference": rc.get(role, 0), "current": cc.get(role, 0)}
             for role in sorted(rc.keys() | cc.keys()) if rc.get(role, 0) != cc.get(role, 0)]
    tables = []
    for ordinal, (ref, cur) in enumerate(zip(before["tables"], after["tables"]), 1):
        table = {"table_position": ordinal, "reference_current_top_px": [ref["top"], cur["top"]],
                 "reference_current_height_px": [ref["height"], cur["height"]],
                 "reference_current_visible_rows": [ref["rows"], cur["rows"]], "rows": []}
        reference_rows = {r["row"]: r for r in ref["samples"]}
        for cell in cur["samples"]:
            row = reference_rows.get(cell["row"])
            if not row:
                continue
            changed = {"position": row["row"], "reference_current_top_px": [row["top"], cell["top"]],
                       "reference_current_height_px": [row["height"], cell["height"]]}
            widgets = []
            for pos, (old, new) in enumerate(zip(row["widgets"], cell["widgets"]), 1):
                if old["tag"] != new["tag"]:
                    continue
                differences = {k: [old[k], new[k]] for k in old if k != "tag" and old[k] != new[k]}
                if differences:
                    widgets.append({"position": pos, "tag": old["tag"], "reference_current_px": differences})
            if widgets:
                changed["sampled_widgets"] = widgets
            if widgets or row["height"] != cell["height"] or row["top"] != cell["top"]:
                table["rows"].append(changed)
        if table["rows"] or ref["top"] != cur["top"] or ref["height"] != cur["height"] or ref["rows"] != cur["rows"]:
            tables.append(table)
    return {"source": "separate rendering matched both scored screenshot digests",
            "visible_role_count_differences": roles, "sampled_table_count": [len(before["tables"]), len(after["tables"])],
            "table_comparisons": tables,
            "comparison_basis": "Visible table, row and same-tag widget positions. A position identifies "
                                "a measurement, not an element identity or a causal CSS declaration."}


def design_repair_evidence(result, previous_result=None, *, primary=None):
    """Locate failing retained regions from the scored receipt, independently of the stop policy."""
    if result.get("issue") or result.get("verdict") != "CHANGES_REQUIRED":
        return {}
    required = set(result.get("design_scope", {}).get("required_items", []))
    progress = result.get("progress") or {}
    targeted = set((progress.get("design_repair") or {}).get("items", []))
    regressed = set(progress.get("regressed_items", []))
    old_rows = {r["id"]: r for r in (previous_result or {}).get("items", [])}
    eligible = []
    for row in result.get("items", []):
        visual = row.get("visual_evidence") or {}
        if (row["id"] in required and row.get("checker") == "gargli-design"
                and row["status"] == "FAIL" and row.get("code") == "DESIGN_MISMATCH"
                and visual.get("coordinate_space") == "retained region CSS pixels"
                and visual.get("reference_sha256") and visual.get("current_sha256")
                and visual.get("repair_axes")):
            eligible.append(row)
    eligible.sort(key=lambda row: (row["id"] != primary, row["id"] not in targeted, row["id"] not in regressed))
    regions = []
    for row in eligible[:3]:
        item = row["id"]
        visual = row["visual_evidence"]
        patches = visual.get("patches", [])
        axes = visual["repair_axes"]
        evidence = {"item": item, "basis": row["basis"], "coordinates": visual["coordinate_space"],
                    "overlap": visual["viewport"], "reference_sha256": visual["reference_sha256"],
                    "current_sha256": visual["current_sha256"],
                    "pixels": visual["threshold"], "geometry": axes.get("geometry")}
        if patches:
            evidence["densest_patches"] = patches[:3]
            evidence["sample_extent_y_px"] = [min(p["y"] for p in patches),
                                              max(p["y"] + p["height"] for p in patches)]
            evidence["sampled_pixels"] = sum(p["changed_pixels"] for p in patches)
            evidence["all_changed_overlap_pixels"] = visual["changed_pixels"]
        controls = axes.get("controls") or {}
        if controls.get("match") is False:
            examples = controls.get("examples", [])
            evidence["control_sequence"] = {
                "reference_count": controls["reference_count"], "current_count": controls["current_count"],
                "mismatched_positions": controls.get("mismatch_count"),
                "bounded_examples": [{"position": e["position"], "difference": {
                    k: v for k, v in e.items() if k not in {"position", "current", "reference"}},
                    **{side: e[side] for side in ("reference", "current") if e.get(side)}} for e in examples[:4]]}
            boxes = [e[side]["bounds"] for e in examples[:4] for side in ("reference", "current")
                     if (e.get(side) or {}).get("bounds")]
            if boxes and patches:
                evidence["sampled_control_boxes_overlap_any_reported_patch"] = any(
                    _overlaps(box, patch) for box in boxes for patch in patches)
        if visual.get("style_differences"):
            evidence["landmark_differences"] = visual["style_differences"][:6]
        previous = old_rows.get(item, {})
        prior = previous.get("visual_evidence") or {}
        if (previous.get("checker") == row["checker"] and previous.get("case") == row.get("case")
                and prior.get("threshold", {}).get("metric") == visual["threshold"].get("metric")
                and prior.get("reference_sha256") and not (previous_result or {}).get("issue")):
            evidence["previous_observation"] = {
                "observed_metric": prior["threshold"]["observed"],
                "same_reference_capture": prior["reference_sha256"] == visual["reference_sha256"],
                "same_current_capture": prior.get("current_sha256") == visual["current_sha256"],
                "same_reported_geometry": (prior.get("repair_axes") or {}).get("geometry") == axes.get("geometry"),
                "same_reported_control_comparison": prior.get("control_comparison") == visual.get("control_comparison")
            }
        regions.append(evidence)
    if not regions:
        return {}
    return {"version": 1, "regions": regions,
            "inspection": "Locate the densest measured patches inside each retained region. Compare nearby "
                          "repeated rows, boundaries and their spacing across the reference and product. "
                          "Address the independently measured control sequence, including roles outside the "
                          "pixel patches. Examples sample a bounded prefix of mismatches. A changed screenshot "
                          "or CSS declaration alone does not establish which discrepancy was repaired."}


def describe(run, compared, *, previous=None):
    result = run.get("result") or {}
    rows = result.get("items", [])
    prior = {i["id"]: i for i in (compared["result"]["items"] if compared else [])}
    progress = result.get("progress", {})
    failed = [r for r in rows if r["status"] != "PASS"]
    passed = [r["id"] for r in rows if r["status"] == "PASS"]
    reason = run.get("lineage_stop_reason") or run.get("stop_reason") or run.get("current_issue")
    # The submitted source can be historical even if its recorded QA was conclusive.
    current = (run["state"] == "FINISHED" and run["current_verdict"] in {"PASSED", "CHANGES_REQUIRED"}
               and not run.get("current_issue") and not result.get("issue"))
    action = run["next_action"]
    guidance = {
        "action": action, "reason": reason, "submission": _run_ref(run),
        "compared_to": _run_ref(compared) if compared else None,
        "passes_observed": len(passed), "items_observed": len(rows),
        "protect_items": passed if current else [],
        "remaining_items": [r["id"] for r in failed],
        "best_run_id": progress.get("best_run_id"), "best_snapshot": progress.get("best_snapshot"),
        "stagnant_attempts": progress.get("stagnant_attempts"), "patience": progress.get("patience"),
        "coverage_candidate": progress.get("coverage_candidate"),
        "improved_items": progress.get("improved_items", []), "regressed_items": progress.get("regressed_items", []),
        "remaining_revisions": run["remaining_revisions"],
    }
    if action == "resubmit_stable_snapshot":
        guidance.update(protect_items=[], instruction=(
            "Edits overlapped the check. Wait for all edits and generated files to settle, then read the "
            "current snapshot and submit it with a fresh request ID. Only a settled submission can supply "
            "product repair evidence."))
        return guidance
    if current and previous and (action == "revise" or reason == "NO_PROGRESS"):
        identical = _unchanged_renders(run, previous, failed)
        if identical:
            guidance["unchanged_renders"] = {
                "items": identical, "previous_submission": _run_ref(previous),
                "observation": "The source snapshot changed. The scored screenshot bytes match the previous "
                               "submission for these cases in the same state and viewport.",
            }
            if action == "revise":
                guidance["unchanged_renders"]["next_inspection"] = (
                    "Locate the observed boxes in the product. Trace a visible displacement through its layout "
                    "ancestors and contributing siblings, including those outside the viewport.")
    lost = {r["id"] for r in failed if prior.get(r["id"], {}).get("status") == "PASS"}
    previous_result = (previous or {}).get("result")
    priority = None
    if current and action == "revise":
        comparable = (previous and previous.get("state") == "FINISHED"
                      and previous.get("attempt") == run["attempt"] - 1
                      and all(run.get(k) and run[k] == previous.get(k) for k in ("contract_digest", "lineage")))
        priority = repair_priority.select(result, lost=lost, previous_result=previous_result if comparable else None)
        if priority:
            guidance["repair_priority"] = priority
    primary = priority["item"] if priority else None
    if current and (action == "revise" or reason == "NO_PROGRESS"):
        observation = design_repair_evidence(result, previous_result, primary=primary)
        if observation:
            guidance["design_diagnostic"] = observation
    if action == "stop":
        if reason == "CHECKER_REVIEW_REQUIRED":
            guidance["checker_errors"] = [
                {"item": r["id"], "checker": r["checker"], "code": r["code"], "observed": r["observed"],
                 "evidence": r["evidence"]} for r in rows if r["code"] in CHECKER_FAULT_CODES]
            guidance["product_failures"] = [r["id"] for r in rows if r["status"] == "FAIL"]
            guidance["instruction"] = ("Report the checker faults and any independently observed product failures. "
                                       "An operator must fix and review the checker before another submission.")
            return guidance
        guidance["instruction"] = "Report this stop, the observed score and unresolved items. End this repair."
        return guidance
    if action == "report":
        guidance["instruction"] = "Report the verified result for this submission."
        return guidance

    regressed = set(progress.get("regressed_items", []))
    # Restoring lost passes and containing a regression precedes other repairs.
    repair = progress.get("design_repair") or {}
    repair_items = set(repair.get("items", []))
    if current and repair_items:
        guidance["design_repair"] = repair
    ordered = sorted(failed, key=lambda r: (r["id"] != primary, r["id"] not in lost,
                                             r["id"] not in repair_items, r["id"] not in regressed))
    required = set(result.get("design_scope", {}).get("required_items", []))
    if current and required:
        shared = _shared_design_styles(ordered, required)
        if shared:
            guidance["shared_style_differences"] = shared
            guidance["shared_style_inspection"] = (
                "Compare the example regions and inspect their shared CSS or components. These are repeated "
                "computed measurements. Verify which implementation rule accounts for each difference.")
    focus = []
    for row in ordered:
        item = row["id"]
        detail = {"item": item, "status": row["status"], "code": row["code"]}
        if item in prior:
            detail["prior_status"] = prior[item]["status"]
            detail["metric_deltas"] = _deltas(prior[item], row)
        visual = row.get("visual_evidence")
        if visual:
            if row.get("checker") == "gargli-design" and item in required:
                detail["design_basis"] = row["basis"]
            # Keep regions and signed offsets early in the model's tool response.
            detail["location"] = {k: visual[k] for k in ("viewport", "bbox", "patches", "repair_axes", "elements", "style_differences", "threshold")
                                  if k in visual}
            old = prior.get(item, {}).get("visual_evidence", {})
            if old.get("reference_sha256") == visual["reference_sha256"] and old.get("viewport") == visual["viewport"]:
                if item in regressed:
                    pixels = _thumbnail_change(old, visual)
                    if pixels:
                        detail["location"]["thumbnail_change_since_comparison"] = pixels
                anchors = {e["label"]: e for e in old.get("elements", [])}
                changed = []
                for e in visual.get("elements", []):
                    previous = anchors.get(e["label"])
                    if previous and previous["reference"] == e["reference"] and previous["current"] != e["current"]:
                        changed.append({"label": e["label"], "compared_bounds": previous["current"],
                                        "current_bounds": e["current"]})
                if changed:
                    detail["location"]["changed_since_comparison"] = changed
        if item in regressed:
            detail["regressed_since_comparison"] = True
        if "layout_evidence" in row:
            detail["layout"] = layout.describe(row["layout_evidence"])
        elif "layout_evidence_issue" in row:
            detail["layout_evidence_issue"] = row["layout_evidence_issue"]
        elif "layout_evidence_item_id" in row:
            detail["layout_evidence_item_id"] = row["layout_evidence_item_id"]
        focus.append(detail)
    if progress.get("targeted_continuation") and "continuation_basis" in progress:
        guidance["continuation_basis"] = progress["continuation_basis"]
    guidance.update(focus_items=focus, restore_items=[r["id"] for r in ordered if r["id"] in lost],
                    targeted_continuation=bool(progress.get("targeted_continuation")),
                    instruction=("Use the observed location and comparison when available. Make a local product "
                                 "change and keep the protected cases passing. Recheck the changed snapshot "
                                 "against the same checklist in this conversation."))
    if priority:
        guidance["instruction"] = (
            "Start with repair_priority.item and its failing axis. Check whether the same measured discrepancy "
            "can be corrected together in related_items. Preserve protect_items and satisfied_axes. Before "
            "submitting, verify the primary change or identify its concrete conflict and work on the next "
            "independent blocker. Recheck the changed snapshot against the same checklist.")
    return guidance
