"""Present one observed run and its comparison to the active coding agent."""

import base64
from decimal import Decimal
import math

from . import layout, png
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
    lost = {r["id"] for r in failed if prior.get(r["id"], {}).get("status") == "PASS"}
    # Restoring lost passes and containing a regression precedes other repairs.
    ordered = sorted(failed, key=lambda r: (r["id"] not in lost, r["id"] not in regressed))
    focus = []
    for row in ordered:
        item = row["id"]
        detail = {"item": item, "status": row["status"], "code": row["code"]}
        if item in prior:
            detail["prior_status"] = prior[item]["status"]
            detail["metric_deltas"] = _deltas(prior[item], row)
        visual = row.get("visual_evidence")
        if visual:
            # Keep regions and signed offsets early in the model's tool response.
            detail["location"] = {k: visual[k] for k in ("viewport", "bbox", "patches", "elements", "threshold")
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
    return guidance
