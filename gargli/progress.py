"""Compare two submissions of one frozen checklist without changing its acceptance criteria."""
from decimal import Decimal
from fractions import Fraction


def repair_policy(raw=None, *, version=3, scoped_design=False):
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
    if type(version) is not int or version not in (1, 2, 3):
        raise ValueError("unsupported repair policy version")
    policy = {"version": version, "max_revisions": revisions, "patience": patience}
    if scoped_design:
        if version != 3:
            raise ValueError("Scoped design recovery requires repair policy version 3")
        policy["design_recovery"] = 1
    return policy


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


def _metric_step(previous, latest, number):
    if (not latest or latest["direction"] != previous["direction"]
            or latest["min_delta"] != previous["min_delta"]):
        return None
    # Read the registered decimal values, including e.g. 0.3 - 0.2 == 0.1.
    delta = number(str(latest["value"])) - number(str(previous["value"]))
    if previous["direction"] == "minimize":
        delta = -delta
    threshold = number(str(previous["min_delta"]))
    return int(delta >= threshold) - int(delta <= -threshold)


def _compare_items(best, current, number=Decimal):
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
            step = _metric_step(previous, latest, number)
            if step is None:
                losses.add(key)
                metrics_comparable = False
            elif step > 0:
                gains.add(key)
            elif step < 0:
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


def _failure_metrics(rows):
    return {key: row["progress_metrics"] for key, row in rows.items()
            if row["status"] == "FAIL" and row.get("progress_metrics")}


def _metric_changes(reference, current):
    """Keep metric identities: improvement on one axis cannot offset damage on another."""
    gains, losses = set(), set()
    for key, metrics in reference.items():
        if current[key]["status"] == "PASS":
            continue
        observed = current[key].get("progress_metrics", {})
        for name, old in metrics.items():
            movement = _metric_step(old, observed.get(name), Fraction)
            if movement is None:
                return None
            if movement > 0:
                gains.add((key, name))
            elif movement < 0:
                losses.add((key, name))
    return gains, losses


def _advance_frontier(candidate, current, retained):
    # Within this passing set a sub-threshold drift cannot ratchet the reference
    # backwards. Each component keeps its best observed measurement.
    metrics = {}
    for key, values in _failure_metrics(current).items():
        metrics[key] = dict(values)
        for name, old in retained.get(key, {}).items():
            new = values[name]
            better = min if old["direction"] == "minimize" else max
            metrics[key][name] = better((old, new), key=lambda measure: measure["value"])
    return {"run_id": candidate["run_id"], "snapshot": candidate["input_digest"],
            "attempt": candidate["attempt"], "metrics": metrics}


def _continuation_basis(current, prior, best, saved_passes, retained):
    previous = {r["id"]: r for r in prior}
    passed = _passed(current.values())
    previous_passes = _passed(previous.values())
    if not passed >= (saved_passes | previous_passes | _passed(best)):
        return None
    step = _metric_changes(_failure_metrics(previous), current)
    frontier = _metric_changes(retained, current)
    if step is None or frontier is None:
        return None
    step_gains, step_losses = step
    frontier_gains, frontier_losses = frontier
    if step_losses:
        return None
    if passed > saved_passes and passed > previous_passes:
        # A new case can be verified while carrying an older failing metric (the
        # strict best stays intact). This change must not introduce a new loss.
        before = _metric_changes(retained, previous)
        if before is not None and frontier_losses <= before[1]:
            return "coverage_gain"
    if not frontier_losses and step_gains & frontier_gains:
        return "metric_gain"
    return None


def _measured_continuation(candidate, current, previous, best, state, comparable):
    prior = previous["result"] if previous else None
    progress = prior["progress"] if prior else {}
    saved = progress.get("coverage_candidate")
    frontier = progress.get("metric_frontier")
    passed = _passed(current.values())
    saved_passes = set(saved["passed_items"]) if saved else set()
    retained = frontier["metrics"] if frontier else {}
    basis = None
    if state in ("baseline", "complete") and _fully_observed(current.values()):
        basis = state
    elif (state in ("improved", "mixed") and comparable and _fully_observed(current.values())
          and _fully_observed(prior["items"]) and _fully_observed(best["result"]["items"])
          and candidate["input_digest"] not in {previous["input_digest"], best["input_digest"],
                                                 frontier["snapshot"] if frontier else None}):
        basis = _continuation_basis(current, prior["items"], best["result"]["items"], saved_passes, retained)
    if basis:
        if state != "mixed" or passed > saved_passes:
            saved = {"run_id": candidate["run_id"], "snapshot": candidate["input_digest"],
                     "attempt": candidate["attempt"], "passed_items": sorted(passed)}
        frontier = _advance_frontier(candidate, current, {} if passed > saved_passes else retained)
    return {"coverage_candidate": saved, "metric_frontier": frontier, "continuation_basis": basis,
            "targeted_continuation": state == "mixed" and basis is not None}


_DESIGN_PAGE_LIMIT = 2
_DESIGN_PIXEL_STEP = Fraction(1, 1000)


def _design_observations(rows, pages):
    """Only the built-in scorer can supply these axes for a frozen design case."""
    observations = {}
    for key in pages:
        row = rows.get(key, {})
        visual = row.get("visual_evidence", {})
        pixel = row.get("progress_metrics", {}).get("changed_fraction", {})
        if (row.get("checker") != "gargli-design" or row.get("status") not in ("PASS", "FAIL")
                or pixel.get("direction") != "minimize" or pixel.get("min_delta") != float(_DESIGN_PIXEL_STEP)
                or type(pixel.get("value")) not in (float, int) or not 0 <= pixel["value"] <= 1
                or type(visual.get("geometry_within_tolerance")) is not bool
                or type(visual.get("controls_match")) is not bool or not visual.get("reference_sha256")):
            return {}
        observations[key] = {
            "pixels": pixel["value"], "geometry": int(not visual["geometry_within_tolerance"]),
            "controls": int(not visual["controls_match"]), "reference": visual["reference_sha256"],
        }
    return observations


def _page_movement(before, after):
    """A pixel movement is material at the scorer's registered min_delta; the other axes are binary."""
    gain, loss = set(), set()
    for axis, threshold in (("pixels", _DESIGN_PIXEL_STEP), ("geometry", 1), ("controls", 1)):
        difference = Fraction(str(before[axis])) - Fraction(str(after[axis]))
        if difference >= threshold:
            gain.add(axis)
        elif difference <= -threshold:
            loss.add(axis)
    return gain, loss


def _design_continuation(fields, pages, candidate, current, previous, state, comparable):
    """Allow a bounded, named page repair only alongside independently measured gains."""
    prior = previous["result"] if previous else {}
    previous_progress = prior.get("progress", {})
    ledger = previous_progress.get("design_recovery_state", {})
    protected = set(ledger.get("protected_items", ()))
    credited = list(ledger.get("credited_pages", ()))
    high_water = dict(ledger.get("best_pixels", {}))
    active = previous_progress.get("design_repair")
    prior_rows = {i["id"]: i for i in prior.get("items", ())}
    observed = _design_observations(current, pages) if _fully_observed(current.values()) else {}
    before = _design_observations(prior_rows, pages)
    passed = _passed(current.values())
    losses, gains = {}, set()
    for key in observed.keys() & before.keys():
        point, old = observed[key], before[key]
        better, worse = _page_movement(old, point)
        if worse and key not in passed:
            losses[key] = sorted(worse)
        record = high_water.get(key)
        if ("pixels" in better and record and record["reference"] == old["reference"] == point["reference"]
                and "pixels" in _page_movement({**point, "pixels": record["value"]}, point)[0]):
            gains.add(pages[key])
    step = _metric_changes(_failure_metrics(prior_rows), current) if observed and before else None
    recovered = False
    if active and observed and all(
            observed[key]["reference"] == baseline["reference"]
            and not (_page_movement(baseline, observed[key])[1] & set(active["axes"][key]))
            for key, baseline in active["before"].items()):
        recovered = True
        active = None

    if previous and (not observed or not before or not passed >= protected or losses):
        # Strict-incumbent comparison alone can overlook an intermediate PASS
        # or a newly failing layout/control axis hidden behind a better pixel score.
        fields.update(continuation_basis=None, targeted_continuation=False,
                      coverage_candidate=previous_progress.get("coverage_candidate"),
                      metric_frontier=previous_progress.get("metric_frontier"))

    known = {previous.get("input_digest") if previous else None, previous_progress.get("best_snapshot"),
             (previous_progress.get("coverage_candidate") or {}).get("snapshot")}
    eligible = (comparable and before and observed and passed >= protected and _fully_observed(prior_rows.values())
                and candidate["input_digest"] not in known and step is not None)
    if recovered and eligible and not losses and not step[1] and state in ("mixed", "flat", "improved"):
        fields.update(continuation_basis="regressed_page_restored", targeted_continuation=True)
    if (state in ("mixed", "improved") and eligible and not active
            and not fields["continuation_basis"] and len(credited) < _DESIGN_PAGE_LIMIT
            and losses):
        loss_pages = {pages[key] for key in losses}
        if (len(loss_pages) == 1
                and all(key in losses for key, _ in step[1])
                and all(before[key]["reference"] == observed[key]["reference"] for key in losses)):
            page = next(iter(loss_pages))
            gains.discard(page)
            # One new PASS plus progress elsewhere, or independent all-time
            # pixel improvements on at least two other pages. A cycle pays nothing.
            if page not in credited and gains and (passed > protected or len(gains) >= 2):
                credited.append(page)
                active = {"page": page, "items": sorted(losses), "axes": losses,
                          "before": {key: before[key] for key in losses},
                          "issued_at_attempt": candidate["attempt"]}
                fields.update(continuation_basis="repair_regressed_page", targeted_continuation=True)
    if observed and state != "blocked":
        # The best recoverable PASS coverage can expand on a run that earns
        # no retry. Keeping that checkpoint does not change the stop decision.
        if passed > protected:
            fields["coverage_candidate"] = {"run_id": candidate["run_id"], "snapshot": candidate["input_digest"],
                                            "attempt": candidate["attempt"], "passed_items": sorted(passed)}
        protected |= passed
        for key, point in observed.items():
            old = high_water.get(key)
            if old is None or (point["reference"] == old["reference"] and point["pixels"] < old["value"]):
                high_water[key] = {"reference": point["reference"], "value": point["pixels"]}
    fields["design_recovery_state"] = {"protected_items": sorted(protected), "credited_pages": credited,
                                       "best_pixels": high_water}
    if active:
        fields["design_repair"] = active


def assess(policy, expected_ids, candidate, result, *, previous, best, uncertain, design_pages=None):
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
            # V1/V2 replay their original Decimal precision. V3 compares even
            # widely separated finite exponents without rounding a near miss up.
            number = Fraction if policy["version"] == 3 else Decimal
            improved, regressed, comparable = _compare_items(best["result"]["items"], current, number)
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
    promote = state in {"complete", "baseline", "improved"}
    credited_mixed = False
    if policy["version"] == 3:
        coverage_fields = _measured_continuation(candidate, current, previous, best, state, comparable)
        if design_pages and policy.get("design_recovery") == 1:
            _design_continuation(coverage_fields, design_pages, candidate, current, previous, state, comparable)
        credited_mixed = coverage_fields["targeted_continuation"]
        if state == "improved":
            promote = coverage_fields["continuation_basis"] not in (None, "repair_regressed_page")
    if reason is None:
        if promote:
            best = candidate
            streak = 0
        elif credited_mixed and coverage_fields.get("continuation_basis") == "repair_regressed_page":
            # Admit one targeted remedy. Its next flat measurement consumes
            # the chance; measured recovery restores the usual patience.
            streak = policy["patience"] - 1
        elif credited_mixed:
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
