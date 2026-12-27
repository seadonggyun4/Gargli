"""Run a locally configured checker and bind its observations to named cases.

The operator trusts the checker and its working directory. The child is not
sandboxed by this module. Reports are read only from this invocation's stdout.
"""
import hashlib
import json
import math
import os
import re
import selectors
import signal
import subprocess
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path

from . import business_evidence, design_components, layout, visual
from .png import ComparisonBudget
from .browser import PIXEL_METRIC, browser_result


ADAPTER_VERSION = 1
FORMATS = {"cases-json", "playwright-json", "playwright-browser"}
OUTPUT_LIMIT = 4 * 1024 * 1024  # Combined stdout and stderr, before parsing.
IDENTITY_OUTPUT_LIMIT = 4096
COMPOSE_IMAGE_KIND = "docker-compose-image-config"
SERVICE_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")
SHA256 = re.compile(r"[0-9a-f]{64}")
OBSERVATION_LIMIT = 2048
CHECKER_FAULT_CODES = {"CHECKER_ERROR", "INVALID_CHECKER_ERROR", "INVALID_REPORT", "LAUNCH_ERROR"}


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _finite_number(value):
    # Only finite binary64-compatible JSON numbers. Reject bool (a subclass of int).
    return (type(value) is int and abs(value) <= 2**53 - 1
            or type(value) is float and math.isfinite(value))


def _validate_metrics(definitions):
    if not isinstance(definitions, dict) or not 1 <= len(definitions) <= 16:
        raise ValueError("progress_metrics needs between 1 and 16 named metrics")
    for name, definition in definitions.items():
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_.-]{0,63}", name):
            raise ValueError("invalid progress metric name")
        if (not isinstance(definition, dict) or set(definition) != {"direction", "min_delta"}
                or definition["direction"] not in ("minimize", "maximize")
                or not _finite_number(definition["min_delta"]) or definition["min_delta"] <= 0):
            raise ValueError("a metric needs a fixed direction and a finite positive min_delta")


def validate_checker(spec):
    if not isinstance(spec, dict) or not isinstance(spec.get("format"), str) or not spec["format"]:
        raise ValueError("checker needs a report format")
    if "case_selection" in spec and (spec["case_selection"] != "requested-v1"
            or spec["format"] != "cases-json" or spec["target_mode"] != "local-process"):
        raise ValueError("requested-v1 case selection requires a local cases-json checker")
    if "service_binding" in spec:
        binding = spec["service_binding"]
        if isinstance(binding, dict) and "component_set" in binding:
            if spec.get("target_mode") != "external-service" or spec["format"] != "cases-json":
                raise ValueError("A component set requires an external cases-json design checker.")
            design_components.validate(binding)
        else:
            if (spec.get("target_mode") != "external-service" or spec["format"] != "cases-json"
                    or not isinstance(binding, dict)
                    or not {"service", "deployment", "probe_timeout_seconds"} <= binding.keys()):
                raise ValueError("service_binding requires a cases-json external-service checker and exact identity fields")
            optional = binding.keys() - {"service", "deployment", "probe_timeout_seconds"}
            if optional not in (set(), {"environment"}, {"environment", "deployment_kind", "instance"}):
                raise ValueError("Compose service_binding needs environment, deployment_kind and instance together")
            if "deployment_kind" in binding and (binding["deployment_kind"] != COMPOSE_IMAGE_KIND
                                                  or not _matches(SHA256, binding["instance"])):
                raise ValueError("Compose service_binding needs docker-compose-image-config and an instance SHA-256")
            if not _matches(SERVICE_NAME, binding["service"]) or not _matches(SHA256, binding["deployment"]):
                raise ValueError("service_binding needs a service identifier and an immutable lowercase SHA-256 deployment")
            if "environment" in binding and not _matches(SERVICE_NAME, binding["environment"]):
                raise ValueError("service_binding needs a bounded environment identifier")
        timeout = binding["probe_timeout_seconds"]
        if type(timeout) is not int or not 1 <= timeout <= 30:
            raise ValueError("probe_timeout_seconds must be an integer between 1 and 30")
    if "progress_metrics" in spec:
        if spec["format"] != "cases-json":
            raise ValueError("custom progress_metrics require a cases-json checker")
        _validate_metrics(spec["progress_metrics"])
    if "layout_diagnostics" in spec and (spec["format"] != "cases-json" or type(spec["layout_diagnostics"]) is not bool):
        raise ValueError("layout_diagnostics is a boolean option for a trusted cases-json checker")
    argv = spec.get("argv")
    if (not isinstance(argv, list) or not 1 <= len(argv) <= 256
            or not all(isinstance(arg, str) and "\0" not in arg for arg in argv)
            or not argv[0].strip() or sum(map(len, argv)) > 65536):
        raise ValueError("checker needs an exact argv array")
    timeout = spec.get("timeout_seconds", 30)
    if type(timeout) is not int or not 1 <= timeout <= 300:
        raise ValueError("timeout_seconds must be an integer between 1 and 300")


def _capture(child, deadline, buffers, limit):
    size = 0
    with selectors.DefaultSelector() as selector:
        for name, stream in (("stdout", child.stdout), ("stderr", child.stderr)):
            selector.register(stream, selectors.EVENT_READ, name)
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "TIMEOUT"
            for key, _ in selector.select(remaining):
                chunk = os.read(key.fd, min(65536, limit - size + 1))
                if not chunk:
                    selector.unregister(key.fd)
                    continue
                room = limit - size
                buffers[key.data].extend(chunk[:room])
                size += len(chunk)
                if size > limit:
                    return "OUTPUT_LIMIT"
    try:
        child.wait(timeout=max(0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        return "TIMEOUT"
    return "EXITED"


def _stop_group(child):
    # The group is created for this invocation only. Include descendants
    # retaining pipes after the foreground checker has exited.
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        child.wait(timeout=1)
    except subprocess.TimeoutExpired:
        return False
    return True


def _execute(spec, root, buffers, *, phase=None, browser_cache=None, requested_cases=None, design_request=None, state_request=None, business_request=None):
    if os.name != "posix":
        return None, "UNSUPPORTED_PLATFORM"
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "TMPDIR") if k in os.environ}
    if requested_cases is not None:
        env["GARGLI_CASE_IDS"] = json.dumps(requested_cases, ensure_ascii=True, separators=(",", ":"))
    if browser_cache and os.path.isabs(browser_cache):
        env["PLAYWRIGHT_BROWSERS_PATH"] = browser_cache
    if design_request is not None:
        env["GARGLI_DESIGN_REQUEST"] = str(design_request)
    if state_request is not None:
        env["GARGLI_DESIGN_STATE_REQUEST"] = str(state_request)
    if business_request is not None:
        env["GARGLI_BUSINESS_REQUEST"] = str(business_request)
    if phase is not None:
        env["GARGLI_SERVICE_PHASE"] = phase
    is_probe = phase == "identity"
    timeout = spec["service_binding"]["probe_timeout_seconds"] if is_probe else spec.get("timeout_seconds", 30)
    started = time.monotonic()
    try:
        child = subprocess.Popen(spec["argv"], cwd=root, env=env, start_new_session=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except (OSError, ValueError):
        return None, "LAUNCH_ERROR"
    try:
        reason = _capture(child, started + timeout, buffers, IDENTITY_OUTPUT_LIMIT if is_probe else OUTPUT_LIMIT)
    finally:
        try:
            stopped = child.returncode is not None or _stop_group(child)
        finally:
            child.stdout.close()
            child.stderr.close()
    return child.returncode, reason if stopped else "OUTCOME_UNKNOWN"


def _reject_constant(value):
    raise ValueError(f"invalid JSON number: {value}")


def _unique_fields(pairs):
    obj = {}
    for name, value in pairs:
        if name in obj:
            raise ValueError("duplicate JSON field")
        obj[name] = value
    return obj


def _parse_report(data):
    return json.loads(data.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_reject_constant)


def expected_service_identity(binding, snapshot):
    """Project only identity fields from a validated binding and the submitted inventory."""
    if "component_set" in binding:
        return design_components.expected(binding, snapshot)
    identity = {"service": binding["service"], "deployment": binding["deployment"], "snapshot": snapshot}
    for key in ("environment", "deployment_kind", "instance"):
        if key in binding:
            identity[key] = binding[key]
    return identity


def _identity_observation(value, expected):
    if (not isinstance(value, dict) or value.keys() != expected.keys()
            or not _matches(SERVICE_NAME, value["service"])
            or not _matches(SHA256, value["deployment"])
            or ("snapshot" in expected and not _matches(SHA256, value["snapshot"]))
            or ("environment" in expected and not _matches(SERVICE_NAME, value["environment"]))
            or ("deployment_kind" in expected and (value["deployment_kind"] != COMPOSE_IMAGE_KIND
                                                   or not _matches(SHA256, value["instance"])))):
        return {"reason": "INVALID_IDENTITY", "identity": None}
    if value == expected:
        return {"reason": "VERIFIED", "identity": expected}
    if "environment" not in expected:
        return {"reason": "MISMATCH", "identity": value}
    mismatches = sorted(key for key in expected if expected[key] != value[key])
    # A different service/environment is outside the operator's selection.
    # Identify the conflicting fields without forwarding foreign identifiers.
    same_scope = value["service"] == expected["service"] and value["environment"] == expected["environment"]
    return {"reason": "MISMATCH", "identity": value if same_scope else None, "mismatched_fields": mismatches}


def _binding_issue(expected, observation, *, after=False):
    reason = observation["reason"]
    if expected.get("kind") == design_components.KIND:
        return None if reason == "VERIFIED" else design_components.issue(expected, observation, after)
    if reason == "VERIFIED":
        return None
    if reason != "MISMATCH":
        return "SERVICE_SNAPSHOT_UNVERIFIED"
    if "environment" not in expected:
        return "SERVICE_SNAPSHOT_CHANGED" if after else "SERVICE_SNAPSHOT_UNVERIFIED"
    mismatches = observation["mismatched_fields"]
    if after and "service" not in mismatches and "environment" not in mismatches:
        if "deployment" in mismatches:
            return "SERVICE_SNAPSHOT_CHANGED"
        if "instance" in mismatches:
            return "SERVICE_SNAPSHOT_INSTANCE_CHANGED"
    return "SERVICE_SNAPSHOT_MISMATCH"


def _probe_service(spec, root, expected):
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    exit_code, reason = _execute(spec, root, buffers, phase="identity")
    if reason != "EXITED":
        return {"reason": reason, "identity": None}
    if exit_code != 0:
        return {"reason": "PROBE_EXIT", "identity": None}
    try:
        report = _parse_report(buffers["stdout"])
    except (ValueError, RecursionError):
        report = None
    if expected.get("kind") == design_components.KIND:
        actual = report.get("component_identities") if isinstance(report, dict) and set(report) == {"component_identities"} else None
        if (design_components.business_cases(spec) is not None and isinstance(actual, dict)
                and actual.keys() <= expected["members"].keys()):
            # The operator may only be able to observe some members. Missing
            # evidence blocks every case that needs that member individually.
            actual = {member: actual.get(member) for member in expected["members"]}
        return design_components.observe(expected, actual)
    if isinstance(report, dict) and set(report) == {"service_observation"} and "deployment_kind" in expected:
        # Daemon observations can detect a replacement without provenance for its
        # source. They cannot authenticate any snapshot, including the expected one.
        without_snapshot = {key: value for key, value in expected.items() if key != "snapshot"}
        audit = _identity_observation(report["service_observation"], without_snapshot)
        audit["observation"], audit["identity"] = audit["identity"], None
        if audit["reason"] == "VERIFIED":
            audit["reason"] = "SNAPSHOT_UNAVAILABLE"
        return audit
    value = report["service_identity"] if isinstance(report, dict) and set(report) == {"service_identity"} else None
    return _identity_observation(value, expected)


def _external_execution(spec, root, snapshot, buffers, guard, *, design_request=None, state_request=None, requested_cases=None, business=None):
    """A trusted checker observes the actual deployment; expected identity is never sent to it."""
    binding = spec.get("service_binding")
    audit = {"expected": None, "before": None, "after": None}
    if binding is None or not _matches(SHA256, snapshot):
        return None, "SERVICE_SNAPSHOT_UNVERIFIED", audit
    if "component_set" in binding and ((design_request is None and state_request is None and business is None)
                                       or binding["component_set"]["target_snapshot"] != snapshot):
        return None, "SERVICE_SNAPSHOT_MISMATCH", audit
    if business is not None and not business.bound:
        return None, "SERVICE_SNAPSHOT_UNVERIFIED", audit
    audit["expected"] = expected = expected_service_identity(binding, snapshot)
    audit["before"] = before = _probe_service(spec, root, expected)
    selected = business.select(before) if business is not None else None
    if (business is not None and not selected) or (business is None and before["reason"] != "VERIFIED"):
        reason = "OUTCOME_UNKNOWN" if before["reason"] == "OUTCOME_UNKNOWN" else _binding_issue(expected, before)
        return None, reason, audit
    issue = guard() if guard else None
    if issue:
        return None, issue, audit
    check_env = {"design_request": design_request} if design_request is not None else {}
    if state_request is not None:
        check_env.update(state_request=state_request, requested_cases=requested_cases,
                         browser_cache=os.environ.get("PLAYWRIGHT_BROWSERS_PATH"))
    if business is not None:
        check_env.update(business_request=business.path, requested_cases=selected,
                         browser_cache=os.environ.get("PLAYWRIGHT_BROWSERS_PATH"))
    exit_code, reason = _execute(spec, root, buffers, phase="check", **check_env)
    if reason == "EXITED":
        issue = guard() if guard else None
        if issue:
            return exit_code, issue, audit
        audit["after"] = _probe_service(spec, root, expected)
        if audit["after"]["reason"] == "OUTCOME_UNKNOWN":
            return exit_code, "OUTCOME_UNKNOWN", audit
    return exit_code, reason, audit


def _rows(value):
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise ValueError("expected report rows")
    return value


def _text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected non-empty text")
    value.encode("utf-8", "strict")
    return value


def _reported_metrics(row, definitions):
    if not definitions or "metrics" not in row:
        return {}
    values = row["metrics"]
    if not isinstance(values, dict):
        return {"progress_metrics_issue": "INVALID_METRICS"}
    metrics = {}
    for name, definition in definitions.items():
        if name in values:
            if not _finite_number(values[name]):
                # Avoid comparing a partial vector of potentially misleading measurements.
                return {"progress_metrics_issue": "INVALID_METRICS"}
            metrics[name] = {**definition, "value": values[name]}
    return {"progress_metrics": metrics} if metrics else {}


def _case_rows(report, definitions, requested, preview_budget, layout_budget, expected_identity=None, service_issue=None,
               design_batch=None):
    statuses = {"PASS": ("PASS", "CASE_PASSED"), "FAIL": ("FAIL", "CASE_FAILED"),
                "SKIP": ("UNVERIFIED", "CASE_SKIPPED"), "UNVERIFIED": ("UNVERIFIED", "CASE_UNVERIFIED"),
                "NEEDS_JUDGMENT": ("NEEDS_JUDGMENT", "NEEDS_JUDGMENT")}
    for row in _rows(report["cases"]):
        case = _text(row["id"])
        seen = row.get("observed")
        unbound = service_issue
        attribution = {}
        if expected_identity and expected_identity.get("kind") == design_components.KIND:
            if (design_batch is None or case not in design_batch.cases or row.get("service_identity") is not None
                    or "service_observation" in row):
                unbound = unbound or "SERVICE_SNAPSHOT_UNVERIFIED"
            attribution = {"component_set_sha256": expected_identity["definition_sha256"]}
        elif expected_identity is not None:
            value = row.get("service_identity")
            if "deployment_kind" in expected_identity and "service_observation" in row:
                # Partial daemon observations are probe-only. A mixed report
                # cannot attribute this business response to one instance.
                value = None
            identity = _identity_observation(value, expected_identity)
            unbound = unbound or _binding_issue(expected_identity, identity)
            if "environment" in expected_identity:
                attribution = {"service_attribution": identity}
        if row.get("code") == "CHECKER_ERROR":
            if row.get("status") == "UNVERIFIED" and isinstance(seen, str) and seen.strip():
                detail = "The checker reported an unattributed error." if unbound else _text(seen)[:OBSERVATION_LIMIT]
                yield case, "UNVERIFIED", "CHECKER_ERROR", detail, attribution
            else:
                yield case, "UNVERIFIED", "INVALID_CHECKER_ERROR", (
                    "CHECKER_ERROR requires status UNVERIFIED and a non-empty observation."), attribution
            continue
        if unbound:
            yield case, "UNVERIFIED", unbound, (
                "The response could not be attributed to the submitted deployment."), attribution
            continue
        if design_batch is not None and case in design_batch.cases:
            # The ordinary cases-json PASS/metrics cannot satisfy a reserved design case.
            try:
                outcome = design_batch.score(row, preview_budget)
            except (ValueError, OSError, TypeError, KeyError, IndexError, OverflowError, RecursionError, zlib.error):
                yield case, "UNVERIFIED", "DESIGN_EXTERNAL_NOT_OBSERVED", (
                    "Incomplete or invalid deployed Chromium design evidence for this case."), attribution
            else:
                extra = {k: v for k, v in outcome.items() if k not in {"status", "code", "observed", "evidence"}}
                yield case, outcome["status"], outcome["code"], outcome["observed"], {**attribution, **extra}
            continue
        if not isinstance(seen, str) or not seen.strip():
            yield case, "UNVERIFIED", "MISSING_OBSERVATION", "Checker supplied no observation.", attribution
            continue
        status, code = statuses.get(row["status"], ("UNVERIFIED", "UNKNOWN_CASE_STATUS"))
        extra = _reported_metrics(row, definitions) if status in ("FAIL", "PASS") else {}
        if case in requested and status in ("FAIL", "PASS") and "visual" in row:
            try:
                extra["visual_evidence"] = visual.reported(row["visual"], preview_budget, with_previews=status == "FAIL")
            except (ValueError, TypeError, RecursionError, zlib.error):
                extra["visual_evidence_issue"] = "INVALID_VISUAL_EVIDENCE"
        if case in requested and status == "FAIL" and layout_budget is not None and "layout" in row:
            try:
                geometry = layout.reported(row["layout"], case, extra.get("visual_evidence"))
                if layout_budget.retain(geometry):
                    extra["layout_evidence"] = geometry
                else:
                    extra["layout_evidence_issue"] = "LAYOUT_BUDGET"
            except (ValueError, TypeError, KeyError, RecursionError):
                extra["layout_evidence_issue"] = "INVALID_LAYOUT_EVIDENCE"
        elif status == "FAIL" and layout_budget is not None and "visual_evidence" in extra:
            extra["layout_evidence_issue"] = "LAYOUT_NOT_REPORTED"
        yield case, status, code, _text(seen)[:OBSERVATION_LIMIT], {**extra, **attribution}


def _playwright_case(test):
    results = _rows(test["results"])
    if len(results) != 1 or test["status"] == "flaky":
        return "UNVERIFIED", "AMBIGUOUS_ATTEMPT", "Expected one Playwright attempt."
    run = results[0]
    status = _text(run["status"])
    expected = _text(test["expectedStatus"])
    text = f"Playwright reported {status}, expected {expected}."
    if type(run.get("retry")) is not int or run["retry"] != 0:
        return "UNVERIFIED", "AMBIGUOUS_ATTEMPT", text
    if status == "skipped" or test["status"] == "skipped":
        return "UNVERIFIED", "CASE_SKIPPED", text
    if expected != "passed":
        return "UNVERIFIED", "NONSTANDARD_EXPECTATION", text
    if status == "passed" and test["status"] == "expected" and not run.get("errors") and not run.get("error"):
        return "PASS", "CASE_PASSED", text
    if status == "failed" and test["status"] == "unexpected":
        error = run.get("error") or next(iter(run.get("errors", [])), {})
        detail = error.get("message") if isinstance(error, dict) else None
        return "FAIL", "CASE_FAILED", (_text(detail)[:OBSERVATION_LIMIT] if detail else text)
    return "UNVERIFIED", "INCOMPLETE_ATTEMPT", text


def _playwright_rows(report, requested, browser_cases, root, browser_hashes, preview_budget):
    if _rows(report["errors"]):
        raise ValueError("Playwright reported an out-of-test error")
    pending = list(_rows(report["suites"]))
    seen = set()
    input_cache = {}
    pixel_budget = ComparisonBudget()
    while pending:
        suite = pending.pop()
        pending.extend(_rows(suite.get("suites", [])))
        for spec in _rows(suite["specs"]):
            title = _text(spec["title"])
            for test in _rows(spec["tests"]):
                outcome = _playwright_case(test)
                if title in requested and browser_cases is not None and title not in seen:
                    seen.add(title)
                    status, code, observed, evidence = browser_result(
                        test, browser_cases.get(title), root, outcome, input_cache, browser_hashes, pixel_budget, preview_budget)
                    extra = {"browser_evidence": evidence} if evidence else {}
                    if evidence and "visual_evidence" in evidence:
                        extra["visual_evidence"] = evidence.pop("visual_evidence")
                    if evidence and "pixel_difference_fraction" in evidence and status in ("FAIL", "PASS"):
                        extra["progress_metrics"] = {"pixel_difference_fraction": {
                            **PIXEL_METRIC, "value": evidence["pixel_difference_fraction"]}}
                    yield title, status, code, observed, extra
                else:
                    yield title, *outcome, {}


def _case(status, code, observed, evidence):
    return {"status": status, "code": code, "observed": observed, "evidence": evidence}


def run_checker(spec: dict, cases: list[str], root: Path, *, browser_cases=None, browser_hashes=None,
                preview_budget=None, layout_budget=None, service_snapshot=None, service_guard=None,
                design_invocation=None, state_invocation=None, service_contract=None, service_run=None) -> dict:
    """Project the submitted cases, with a private evidence directory for multi-service business checks."""
    validate_checker(spec)
    options = dict(browser_cases=browser_cases, browser_hashes=browser_hashes,
                   preview_budget=preview_budget, layout_budget=layout_budget,
                   service_snapshot=service_snapshot, service_guard=service_guard,
                   design_invocation=design_invocation, state_invocation=state_invocation)
    binding = spec.get("service_binding", {})
    if design_components.business_cases(spec) is not None:
        if design_invocation is not None or state_invocation is not None:
            raise ValueError("Business evidence cannot fulfill a registered design case.")
        with business_evidence.invocation(binding, service_snapshot, service_contract,
                                          service_run, cases) as business:
            return _run_checker(spec, cases, root, business=business, **options)
    return _run_checker(spec, cases, root, **options)


def _run_checker(spec: dict, cases: list[str], root: Path, *, browser_cases=None, browser_hashes=None, business=None,
                preview_budget=None, layout_budget=None, service_snapshot=None, service_guard=None, design_invocation=None, state_invocation=None) -> dict:
    """Project selected cases from one invocation, plus its shared execution receipt."""
    if design_invocation is not None and (spec.get("target_mode") != "external-service"
                                         or not spec.get("service_binding")
                                         or set(cases) != design_invocation[1].cases.keys()):
        raise ValueError("The registered external design checker must own the exact generated case set.")
    if state_invocation is not None and (
        spec["format"] != "cases-json" or design_invocation is not None
        or set(cases) != set(state_invocation[1].groups)
        or (spec.get("target_mode") == "external-service"
            and "component_set" not in spec.get("service_binding", {}))
    ):
        raise ValueError("The state checker must own the reviewed requirements and service bindings.")
    if preview_budget is None:
        preview_budget = visual.PreviewBudget()
    if not cases or len(set(cases)) != len(cases) or not all(isinstance(c, str) and c for c in cases):
        raise ValueError("expected unique requested case identifiers")
    started_at = datetime.now(timezone.utc).isoformat()
    clock_start = time.monotonic()
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    service_audit = None
    if spec.get("target_mode") == "external-service":
        request_path = design_invocation[0] if design_invocation is not None else None
        state_path = state_invocation[0] if state_invocation is not None else None
        exit_code, reason, service_audit = _external_execution(
            spec, root, service_snapshot, buffers, service_guard, design_request=request_path,
            state_request=state_path, requested_cases=cases, business=business)
    elif state_invocation is not None:
        exit_code, reason = _execute(spec, root, buffers, requested_cases=cases, state_request=state_invocation[0],
                                     browser_cache=os.environ.get("PLAYWRIGHT_BROWSERS_PATH"))
    elif spec.get("case_selection") == "requested-v1":
        exit_code, reason = _execute(spec, root, buffers, requested_cases=cases)
    elif spec["format"] in FORMATS:
        exit_code, reason = _execute(spec, root, buffers)
    else:
        exit_code, reason = None, "UNSUPPORTED_CHECKER"
    receipt = {"adapter_version": ADAPTER_VERSION, "format": spec["format"], "exit_code": exit_code,
               "reason": reason, "outcome_unknown": reason == "OUTCOME_UNKNOWN",
               "started_at": started_at, "elapsed_seconds": time.monotonic() - clock_start}
    expected_identity = None
    service_issue = None
    if service_audit is not None:
        receipt["service_binding"] = service_audit
        expected_identity = service_audit["expected"]
        after = service_audit["after"]
        if after and after["reason"] not in ("VERIFIED", "OUTCOME_UNKNOWN"):
            service_issue = _binding_issue(expected_identity, after, after=True)
            receipt["reason"] = service_issue
    for name, data in buffers.items():
        receipt[f"{name}_sha256"] = hashlib.sha256(data).hexdigest()
        receipt[f"{name}_bytes_captured"] = len(data)
    evidence = f"stdout:sha256:{receipt['stdout_sha256']}"
    selected = {}
    if business is not None:
        if reason != "EXITED":
            selected = {case:business_evidence.unverified(reason) for case in cases}
        else:
            try:
                selected = business.score(_parse_report(buffers["stdout"]), service_audit, exit_code=exit_code)
            except (UnicodeError, ValueError, RecursionError):
                receipt["reason"] = "INVALID_REPORT"
                selected = {case:business_evidence.unverified("INVALID_REPORT") for case in cases}
        return {"cases":selected, "receipt":receipt}
    if state_invocation is not None:
        if reason == "EXITED" and exit_code == 0:
            try:
                parsed = _parse_report(buffers["stdout"])
                if service_audit is None:
                    selected = state_invocation[1].score(parsed, cases)
                else:
                    selected = state_invocation[1].score(parsed, cases, service_audit=service_audit)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
                receipt["reason"] = "INVALID_REPORT"
        for key in cases:
            if key in selected:
                continue
            issue = receipt["reason"] if reason != "EXITED" or service_issue else "DESIGN_STATES_NOT_OBSERVED"
            row = _case("UNVERIFIED", issue, "The required state observations could not be verified.", "")
            row["state_results"] = [
                {"case": state["case"], "kind": state["kind"], "status": "UNVERIFIED", "code": issue}
                for state in state_invocation[1].groups[key]["states"]
            ]
            selected[key] = row
        return {"cases": selected, "receipt": receipt}
    if reason == "EXITED":
        try:
            report = _parse_report(buffers["stdout"])
            requested = set(cases)
            if spec.get("case_selection") == "requested-v1":
                reported = [row["id"] for row in _rows(report["cases"])]
                if set(reported) != requested or len(reported) != len(requested):
                    raise ValueError("Checker did not honor its requested-v1 case selection")
            if spec["format"] == "cases-json":
                diagnostics = (layout_budget or layout.Budget()) if spec.get("layout_diagnostics") else None
                rows = _case_rows(report, spec.get("progress_metrics"), requested, preview_budget, diagnostics,
                                  expected_identity, service_issue, design_invocation[1] if design_invocation else None)
            else:
                bindings = (browser_cases or {}) if spec["format"] == "playwright-browser" else None
                rows = _playwright_rows(report, requested, bindings, root, browser_hashes, preview_budget)
            for case, status, code, observed, extra in rows:
                if case not in requested:
                    continue
                if case in selected:
                    conflicting_fault = code in CHECKER_FAULT_CODES or selected[case]["code"] in CHECKER_FAULT_CODES
                    code = "INVALID_CHECKER_ERROR" if conflicting_fault else "AMBIGUOUS_CASE"
                    status, observed = "UNVERIFIED", "Multiple results match this case."
                    extra = {}
                elif status == "PASS" and exit_code != 0:
                    status, code = "UNVERIFIED", "CHECKER_EXIT"
                    observed = f"Checker returned exit code {exit_code} despite a passing case."
                    extra.pop("progress_metrics", None)
                    extra.pop("visual_evidence", None)
                    extra.pop("visual_evidence_issue", None)
                case_evidence = "" if code.startswith("SERVICE_SNAPSHOT_") else evidence
                selected[case] = {**_case(status, code, observed, case_evidence), **extra}
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            reason = receipt["reason"] = "INVALID_REPORT"
            selected.clear()  # A partial or ambiguous report cannot certify any case.
    if service_issue and reason == "EXITED":
        missing = _case("UNVERIFIED", service_issue, "The deployment could not be verified after the check.", "")
    elif reason == "EXITED":
        missing = _case("UNVERIFIED", "CASE_MISSING", "Checker returned no result for this case.", evidence)
    else:
        missing = _case("UNVERIFIED", reason, f"No usable case report ({reason}).",
                        "" if reason.startswith("SERVICE_SNAPSHOT_") or reason == "OUTCOME_UNKNOWN" else evidence)
    return {"cases": {c: selected.get(c, missing) for c in cases}, "receipt": receipt}
