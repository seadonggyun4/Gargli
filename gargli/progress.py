"""Compare two submissions of one frozen checklist without changing its acceptance criteria."""
from decimal import Decimal


def repair_policy(raw=None, *, version=2):
    """Return the versioned policy stored in a new contract. Budgets include the first run separately."""
    options = {} if raw is None else raw
    if not isinstance(options, dict) or set(options) - {"max_revisions", "patience"}:
        raise ValueError("repair accepts max_revisions and patience")
    revisions = options.get("max_revisions", 12)
    patience = options.get("patience", 2)
    if type(revisions) is not int or not 0 <= revisions <= 64:
        raise ValueError("repair.max_revisions must be an integer from 0 to 64")
    if type(patience) is not int or not 1 <= patience <= 16:
        raise ValueError("repair.patience must be an integer from 1 to 16")
    if type(version) is not int or version not in (1, 2):
        raise ValueError("unsupported repair policy version")
    return {"version": version, "max_revisions": revisions, "patience": patience}


# These stops apply to the reviewed contract. A reviewed successor does not erase
# a pending execution or buy more lineage-level calls, seconds, attempts or IDs.
CONTRACT_STOPS = {"NO_PROGRESS", "HUMAN_REVIEW_REQUIRED", "MISSING_EVIDENCE",
                  "NO_CHECKS", "STALE", "CHECKER_CHANGE_REVIEW_REQUIRED",
                  "CHECKPOINT_UNAVAILABLE"}


def _blocking_reason(result, expected_ids, uncertain):
    if uncertain:
        return "OUTCOME_UNKNOWN"
    if result.get("issue") == "CHECKPOINT_UNAVAILABLE":
        return "CHECKPOINT_UNAVAILABLE"
    verdict = result["verdict"]
    if verdict == "STALE":
        return "STALE"
    if result.get("issue") == "CHECKER_CHANGE_REVIEW_REQUIRED":
        return "CHECKER_CHANGE_REVIEW_REQUIRED"
    if result.get("issue") == "CHECKER_REVIEW_REQUIRED":
        return "CHECKER_REVIEW_REQUIRED"
    items = result["items"]
    if not expected_ids:
        return "NO_CHECKS"
    if len(items) != len(expected_ids) or {i["id"] for i in items} != expected_ids:
        return "MISSING_EVIDENCE"
    if verdict == "BLOCKED" or any(i["status"] == "NEEDS_JUDGMENT" for i in items):
        return "HUMAN_REVIEW_REQUIRED"
    failed_checkers = {i["checker"] for i in items if i["status"] == "FAIL"}
    # A nonzero suite exit can downgrade a passing sibling case while still
    # reporting a genuine, actionable case failure. It cannot certify the sibling.
    eligible = all(i["status"] in {"PASS", "FAIL"} or
                   (i["checker"] in failed_checkers and i["status"] == "UNVERIFIED" and i["code"] == "CHECKER_EXIT")
                   for i in items)
    expected_verdict = "CHANGES_REQUIRED" if failed_checkers else "PASSED"
    if not eligible or verdict != expected_verdict or result.get("issue"):
        return "MISSING_EVIDENCE"
    return None


def _compare_items(best, current):
    """A new incumbent must dominate the old one on observed cases and comparable metrics."""
    gains, losses = set(), set()
    metrics_comparable = True
    for old in best:
        key = old["id"]
        new = current[key]
        if old["status"] == "PASS" or new["status"] == "PASS":
            if old["status"] != new["status"]:
                (gains if new["status"] == "PASS" else losses).add(key)
            continue
        # A measured failure must not disappear behind a less informative result.
        if old["status"] == "FAIL" and new["status"] != "FAIL":
            losses.add(key)
        for name, previous in old.get("progress_metrics", {}).items():
            latest = new.get("progress_metrics", {}).get(name)
            if (not latest or latest["direction"] != previous["direction"]
                    or latest["min_delta"] != previous["min_delta"]):
                losses.add(key)
                metrics_comparable = False
                continue
            # Compare decimal input magnitudes at the declared boundary, avoiding
            # representation artifacts such as 0.3 - 0.2 falling just below 0.1.
            delta = Decimal(str(latest["value"])) - Decimal(str(previous["value"]))
            if previous["direction"] == "minimize":
                delta = -delta
            threshold = Decimal(str(previous["min_delta"]))
            if delta >= threshold:
                gains.add(key)
            elif delta <= -threshold:
                losses.add(key)
    return sorted(gains), sorted(losses), metrics_comparable


def _passed(rows):
    return {row["id"] for row in rows if row["status"] == "PASS"}


def _fully_observed(rows):
    return all(item["status"] in {"PASS", "FAIL"} and not item.get("progress_metrics_issue")
               for item in rows)


def _coverage_candidate(candidate, current, previous, best, state, comparable):
    """Grow the saved set monotonically, even if the strict incumbent takes a different path."""
    prior = previous["result"] if previous else None
    saved = prior["progress"].get("coverage_candidate") if prior else None
    if state == "blocked" or not comparable or not _fully_observed(current.values()):
        return saved, False
    passed = _passed(current.values())
    previous_milestone = set(saved["passed_items"]) if saved else set()
    if not passed.issuperset(previous_milestone):
        return saved, False
    # Equal coverage can track a newly dominating incumbent. A repeat of a mixed
    # snapshot, even under a different request or target hash, cannot earn a retry.
    if state == "mixed":
        if (not _fully_observed(best["result"]["items"]) or not _fully_observed(prior["items"])
                or not passed > previous_milestone or not passed > _passed(best["result"]["items"])
                or not passed > _passed(prior["items"])
                or not _compare_items(prior["items"], current)[2]):
            return saved, False
    elif state not in {"baseline", "improved", "complete"}:
        return saved, False
    return {"run_id": candidate["run_id"], "snapshot": candidate["input_digest"],
            "attempt": candidate["attempt"], "passed_items": sorted(passed)}, state == "mixed"


def assess(policy, expected_ids, candidate, result, *, previous, best, uncertain):
    """Return the progress entry and optional stop. Inputs are from the same write transaction."""
    streak = previous["result"]["progress"]["stagnant_attempts"] if previous else 0
    reason = _blocking_reason(result, expected_ids, uncertain)
    compared_to = best["run_id"] if best else None
    state, improved, regressed = "blocked", [], []
    comparable = True
    current = {}
    if reason is None:
        current = {i["id"]: i for i in result["items"]}
        if best is not None:
            improved, regressed, comparable = _compare_items(best["result"]["items"], current)
        if result["verdict"] == "PASSED":
            state = "complete"
        elif best is None:
            state = "baseline"
        elif regressed:
            state = "mixed" if improved else "regressed"
        else:
            state = "improved" if improved else "flat"
    coverage_fields = {}
    extra_attempt = False
    if policy["version"] == 2:
        saved, gained = _coverage_candidate(candidate, current, previous, best, state, comparable)
        extra_attempt = gained and streak + 1 >= policy["patience"]
        coverage_fields = {"coverage_candidate": saved, "targeted_continuation": extra_attempt}
    if reason is None:
        if state in {"complete", "baseline", "improved"}:
            best = candidate
            streak = 0
        else:
            streak += 1
            if streak >= policy["patience"] and not extra_attempt:
                reason = "NO_PROGRESS"
    return {
        "state": state, "compared_to_run_id": compared_to,
        "passed": sum(item["status"] == "PASS" for item in result["items"]), "total": len(expected_ids),
        "improved_items": improved, "regressed_items": regressed,
        "stagnant_attempts": streak, "patience": policy["patience"],
        "best_run_id": best["run_id"] if best else None,
        "best_snapshot": best["input_digest"] if best else None,
        "best_attempt": best["attempt"] if best else None,
        **coverage_fields,
    }, reason
