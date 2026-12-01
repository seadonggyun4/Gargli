"""Execute a locally configured QA command once and bind its output to named cases.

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

from . import layout, visual
from .png import ComparisonBudget
from .browser import PIXEL_METRIC, browser_result


ADAPTER_VERSION = 1
FORMATS = {"cases-json", "playwright-json", "playwright-browser"}
OUTPUT_LIMIT = 4 * 1024 * 1024  # Combined stdout and stderr, before parsing.
OBSERVATION_LIMIT = 2048
CHECKER_FAULT_CODES = {"CHECKER_ERROR", "INVALID_CHECKER_ERROR", "INVALID_REPORT", "LAUNCH_ERROR"}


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


def _capture(child, deadline, buffers):
    size = 0
    with selectors.DefaultSelector() as selector:
        for name, stream in (("stdout", child.stdout), ("stderr", child.stderr)):
            selector.register(stream, selectors.EVENT_READ, name)
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "TIMEOUT"
            for key, _ in selector.select(remaining):
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    selector.unregister(key.fd)
                    continue
                room = OUTPUT_LIMIT - size
                buffers[key.data].extend(chunk[:room])
                size += len(chunk)
                if size > OUTPUT_LIMIT:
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


def _execute(spec, root, buffers):
    if os.name != "posix":
        return None, "UNSUPPORTED_PLATFORM"
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "TMPDIR") if k in os.environ}
    started = time.monotonic()
    try:
        child = subprocess.Popen(spec["argv"], cwd=root, env=env, start_new_session=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError:
        return None, "LAUNCH_ERROR"
    try:
        reason = _capture(child, started + spec.get("timeout_seconds", 30), buffers)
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


def _case_rows(report, definitions, requested, preview_budget, layout_budget):
    statuses = {"PASS": ("PASS", "CASE_PASSED"), "FAIL": ("FAIL", "CASE_FAILED"),
                "SKIP": ("UNVERIFIED", "CASE_SKIPPED"), "UNVERIFIED": ("UNVERIFIED", "CASE_UNVERIFIED"),
                "NEEDS_JUDGMENT": ("NEEDS_JUDGMENT", "NEEDS_JUDGMENT")}
    for row in _rows(report["cases"]):
        case = _text(row["id"])
        seen = row.get("observed")
        if row.get("code") == "CHECKER_ERROR":
            if row.get("status") == "UNVERIFIED" and isinstance(seen, str) and seen.strip():
                yield case, "UNVERIFIED", "CHECKER_ERROR", _text(seen)[:OBSERVATION_LIMIT], {}
            else:
                yield case, "UNVERIFIED", "INVALID_CHECKER_ERROR", (
                    "CHECKER_ERROR requires status UNVERIFIED and a non-empty observation."), {}
            continue
        if not isinstance(seen, str) or not seen.strip():
            yield case, "UNVERIFIED", "MISSING_OBSERVATION", "Checker supplied no observation.", {}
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
        yield case, status, code, _text(seen)[:OBSERVATION_LIMIT], extra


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
                preview_budget=None, layout_budget=None) -> dict:
    """Project selected cases from one invocation, plus its shared execution receipt."""
    validate_checker(spec)
    if preview_budget is None:
        preview_budget = visual.PreviewBudget()
    if not cases or len(set(cases)) != len(cases) or not all(isinstance(c, str) and c for c in cases):
        raise ValueError("expected unique requested case identifiers")
    started_at = datetime.now(timezone.utc).isoformat()
    clock_start = time.monotonic()
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    if spec["format"] in FORMATS:
        exit_code, reason = _execute(spec, root, buffers)
    else:
        exit_code, reason = None, "UNSUPPORTED_CHECKER"
    receipt = {"adapter_version": ADAPTER_VERSION, "format": spec["format"], "exit_code": exit_code,
               "reason": reason, "outcome_unknown": reason == "OUTCOME_UNKNOWN",
               "started_at": started_at, "elapsed_seconds": time.monotonic() - clock_start}
    for name, data in buffers.items():
        receipt[f"{name}_sha256"] = hashlib.sha256(data).hexdigest()
        receipt[f"{name}_bytes_captured"] = len(data)
    evidence = f"stdout:sha256:{receipt['stdout_sha256']}"
    selected = {}
    if reason == "EXITED":
        try:
            report = json.loads(buffers["stdout"].decode("utf-8"), object_pairs_hook=_unique_fields,
                                parse_constant=_reject_constant)
            requested = set(cases)
            if spec["format"] == "cases-json":
                diagnostics = (layout_budget or layout.Budget()) if spec.get("layout_diagnostics") else None
                rows = _case_rows(report, spec.get("progress_metrics"), requested, preview_budget, diagnostics)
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
                selected[case] = {**_case(status, code, observed, evidence), **extra}
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            reason = receipt["reason"] = "INVALID_REPORT"
            selected.clear()  # A partial or ambiguous report cannot certify any case.
    if reason == "EXITED":
        missing = _case("UNVERIFIED", "CASE_MISSING", "Checker returned no result for this case.", evidence)
    else:
        missing = _case("UNVERIFIED", reason, f"No usable case report ({reason}).", evidence)
    return {"cases": {c: selected.get(c, missing) for c in cases}, "receipt": receipt}
