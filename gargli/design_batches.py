"""Operator-reviewed partitions of required visual states within one official submission."""
import re

from . import inputs


def compile_plan(raw, groups, cases, checker_timeout):
    if not isinstance(raw, list) or not 1 <= len(raw) <= 256:
        raise ValueError("state_batches requires 1–256 explicitly selected batches.")
    if not groups:
        raise ValueError("state_batches requires explicit design requirements.")
    owners = {g["id"]: [s["case"] for s in g["states"]] for g in groups}
    required = {child for children in owners.values() for child in children}
    if required != {case["id"] for case in cases}:
        raise ValueError("Every retained case must have an explicit owner when selecting state_batches.")
    supplements = {}
    generated = set()
    for group in groups:
        ordinary = {state["case"] for state in group["states"] if "surface_for" not in state}
        for state in group["states"]:
            if "surface_for" in state:
                owner = state["surface_for"]
                if owner not in ordinary:
                    raise ValueError("The full-surface observation must belong to its source state and parent.")
                supplements.setdefault(owner, []).append(state["case"])
                generated.add(state["case"])
    batches, used, ids = [], set(), set()
    for batch in raw:
        inputs.fields(batch, ("id",), ("parents", "cases", "timeout_seconds"))
        name = batch["id"]
        if not isinstance(name,str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}",name) or name in ids:
            raise ValueError("Each state batch needs a unique reviewed identifier.")
        ids.add(name)
        by_parent = "parents" in batch
        if by_parent == ("cases" in batch):
            raise ValueError("Select exactly one of parents and cases in each state batch.")
        keys = inputs.strings(batch["parents" if by_parent else "cases"])
        if not set(keys) <= (owners.keys() if by_parent else required):
            raise ValueError("A selected batch member is not a retained parent or state.")
        if by_parent:
            children = [s for key in keys for s in owners[key]]
        else:
            if generated.intersection(keys):
                raise ValueError("Select the source state of a generated surface, which stays in the same batch.")
            children = [child for key in keys for child in [key, *supplements.get(key, ())]]
        if used.intersection(children):
            raise ValueError("A required state is assigned to multiple state batches.")
        used.update(children)
        timeout = batch.get("timeout_seconds", checker_timeout)
        if type(timeout) is not int or not 1 <= timeout <= min(checker_timeout, 300):
            raise ValueError("A state batch timeout must fit the reviewed checker limit (at most 300 seconds).")
        batches.append({"id": name, "cases": children, "timeout_seconds": timeout})
    if required - used:
        raise ValueError("Missing states in reviewed state_batches: " + ", ".join(sorted(required - used)))
    return batches


def reservation(plan, spec):
    checks = [step["timeout_seconds"] for step in plan] if plan else [spec.get("timeout_seconds",30)]
    probe = spec.get("service_binding", {}).get("probe_timeout_seconds")
    return ((3 if probe is not None else 1) * len(checks),
            sum(checks) + (2 * probe * len(checks) if probe is not None else 0))


def _partial(groups, ids):
    selected = set(ids)
    return [{"id":group["id"], "states":[s for s in group["states"] if s["case"] in selected]}
            for group in groups if any(s["case"] in selected for s in group["states"])]


def execute(root, config, frozen, spec, snapshot, head, run_id, guard, run_checker, options, *, request_id=None):
    """Run the already-reserved plan once. Each call has a new nonce and private evidence directory."""
    from . import design_states

    plan = frozen["design_state_batches"]
    plan_hash = inputs.digest(plan)
    groups, all_cases = frozen["design_requirements"], frozen["design_cases"]
    receipts, seen, invalid, states = [], {}, set(), {}
    interrupted = None
    service_binding = spec.get("service_binding")
    for index, step in enumerate(plan):
        changed = guard()
        if changed:
            interrupted = changed
            break
        partial = _partial(groups, step["cases"])
        owners = [g["id"] for g in partial]
        children = set(step["cases"])
        cases = [c for c in all_cases if c["id"] in children]
        binding = {"run_id":run_id, "plan_sha256":plan_hash, "batch_id":step["id"],
                   "ordinal":index + 1, "count":len(plan)}
        try:
            with design_states.invocation(root, config["baseline"], config["target"],
                    frozen["criteria"]["baseline"], snapshot, head, partial, cases,
                    service_binding=service_binding, batch=binding, alias_cases=all_cases,
                    authority=frozen.get("in_app_host"), request_id=request_id, run_id=run_id) as state_request:
                report = run_checker({**spec, "timeout_seconds":step["timeout_seconds"]}, owners, root,
                                     state_invocation=state_request, **options)
                transactions = getattr(state_request[1], "transactions", {})
        except (ValueError, OSError):
            report = {"cases": {}, "receipt":{"reason":"DESIGN_STATES_NOT_OBSERVED", "outcome_unknown":False}}
            transactions = {}
        receipt = report["receipt"]
        reason = receipt["reason"]
        receipts.append({**receipt, **binding, "timeout_seconds":step["timeout_seconds"]})
        for transaction, observations in transactions.items():
            seen.setdefault(transaction, set()).update(observations)
        for group in partial:
            parent = group["id"]
            row = report["cases"].get(parent,{})
            measured = row.get("state_results",[])
            if row.get("status") == "UNVERIFIED":
                invalid.add(parent)
            expected = {s["case"] for s in group["states"]}
            observed_ids = [r.get("case") for r in measured]
            if len(observed_ids) != len(set(observed_ids)) or set(observed_ids) - expected:
                invalid.add(parent)
                measured = []
            for r in measured:
                states[(parent,r["case"])] = r
            for state in group["states"]:
                states.setdefault((parent,state["case"]), {
                    **state, "status":"UNVERIFIED", "code":reason if reason != "EXITED" else "STATE_NOT_REPORTED"})
        if receipt.get("outcome_unknown"):
            interrupted = "OUTCOME_UNKNOWN"
            break
        # Identity checks and measured bytes belong to this batch only. Do
        # not collect another observation after a source change or timeout.
        changed = guard()
        audit = receipt.get("service_binding", {})
        probe_timed_out = any((audit.get(phase) or {}).get("reason") == "TIMEOUT" for phase in ("before", "after"))
        if changed or reason in ("CONTRACT_CHANGED", "TARGET_CHANGED", "TARGET_UNAVAILABLE", "TIMEOUT") or probe_timed_out:
            interrupted = changed or ("TIMEOUT" if probe_timed_out else reason)
            break
    for observations in seen.values():
        if len(observations) > 1:
            for parent, child, _ in observations:
                state = states[parent,child]
                states[parent,child] = {"case":child, "kind":state["kind"], "status":"UNVERIFIED",
                                        "code":"STATE_RESPONSE_REPLAY"}
    results = {}
    for group in groups:
        parent = group["id"]
        children = [states.get((parent,s["case"]), {"case":s["case"], "kind":s["kind"],
                    "status":"UNVERIFIED", "code":interrupted or "STATE_NOT_REPORTED"}) for s in group["states"]]
        results[parent] = design_states.Batch._verdict(children, parent in invalid)
    receipt = {"reason":interrupted or "EXITED", "outcome_unknown":interrupted == "OUTCOME_UNKNOWN",
               "run_id":run_id, "plan_sha256":plan_hash, "expected_batches":len(plan), "batches":receipts}
    if service_binding:
        receipt["service_binding"] = {"scope":"per_batch", "verified_by":"batches"}
    return {"cases":results, "receipt":receipt}
