"""Offline operator readiness observations for a fresh QA submission."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from tempfile import TemporaryDirectory

from . import inputs
from .adapters import expected_service_identity
from .history import HistoryError
from .service import Service


_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)")
_HISTORY_LIMIT = 256 * 1024 * 1024
_EVIDENCE_LIMIT = 256 * 1024


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def validate_policy(policy):
    inputs.fields(policy, ("requirements", "evidence_file"))
    path = Path(inputs.word(policy["evidence_file"]))
    if (path.is_absolute() or not path.parts or path.as_posix() != policy["evidence_file"]
            or ".." in path.parts or any(p in {".git", ".gargli"} for p in path.parts)):
        raise ValueError("preflight evidence must use a canonical operator-relative file path")
    requirements = policy["requirements"]
    if not isinstance(requirements, dict) or len(requirements) > 256:
        raise ValueError("preflight needs an item-to-prerequisites mapping")
    for item, values in requirements.items():
        inputs.word(item)
        inputs.fields(values, (), ("role", "jurisdiction", "fixture"))
        if ("role" in values) != ("jurisdiction" in values) or not all(
                _matches(_TOKEN, token) for token in values.values()):
            raise ValueError("invalid preflight prerequisite labels or missing role/jurisdiction partner")


def _file_stamp(path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise HistoryError("UNSAFE_PREFLIGHT_FILE")
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


@contextmanager
def _input_file(path, stamp):
    # A replaced link or FIFO must not redirect or block a local readiness read.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) != stamp):
            raise HistoryError("UNSAFE_PREFLIGHT_FILE")
        yield stream


@contextmanager
def readonly_history_copy(state):
    # A normal SQLite read-only connection can create or update WAL sidecars.
    # Never open the live history with SQLite. Use a private point-in-time copy
    # including committed WAL frames; fail closed while any source file moves.
    files = {suffix: state.with_name(state.name + suffix) for suffix in ("", "-wal", "-journal")}
    def stamps():
        return {key: _file_stamp(path) for key, path in files.items()}

    original = stamps()
    if not original[""]:
        raise HistoryError("HISTORY_UNAVAILABLE")
    with _input_file(state, original[""]) as source:
        if source.read(16) != b"SQLite format 3\x00":
            raise HistoryError("NOT_GARGLI_HISTORY")
    if original["-journal"] and original["-journal"][2]:
        raise HistoryError("HISTORY_BUSY")
    if sum(s[2] for s in original.values() if s) > _HISTORY_LIMIT:
        raise HistoryError("PREFLIGHT_HISTORY_LIMIT")
    with TemporaryDirectory(prefix="gargli-preflight-") as folder:
        copied = Path(folder) / "history.db"
        for suffix in ("", "-wal"):
            before = original[suffix]
            if before is None:
                continue
            with _input_file(files[suffix], before) as src, Path(str(copied) + suffix).open("xb") as dst:
                remaining = before[2]
                while remaining:
                    chunk = src.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        raise HistoryError("HISTORY_BUSY")
                    remaining -= len(chunk)
                    dst.write(chunk)
        if stamps() != original:
            raise HistoryError("HISTORY_BUSY")
        yield copied
        if stamps() != original:
            raise HistoryError("HISTORY_BUSY")


def _time(value):
    if not _matches(_TIME, value):
        raise ValueError("expected an offset-aware timestamp")
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def _read_evidence(service, policy, contract, snapshot, now):
    path = service.path.resolve().parent / policy["evidence_file"]
    if path.resolve() != path or any(path.is_relative_to(service.root / p)
                                     for p in service.config["target"] + service.config["baseline"]):
        return None, "EVIDENCE_PATH_UNSAFE"
    try:
        before = _file_stamp(path)
        if before is None:
            return None, "EVIDENCE_UNAVAILABLE"
        with _input_file(path, before) as src:
            raw = src.read(_EVIDENCE_LIMIT + 1)
        if len(raw) > _EVIDENCE_LIMIT or before != _file_stamp(path):
            return None, "EVIDENCE_INVALID"
        doc = json.loads(raw.decode(), object_pairs_hook=inputs._unique, parse_constant=inputs.invalid_constant)
        inputs.fields(doc, ("version", "task", "contract", "snapshot", "observed_at", "expires_at",
                            "source_digest", "items"))
        if (type(doc["version"]) is not int or doc["version"] != 1 or not _matches(_DIGEST, doc["source_digest"])
                or not isinstance(doc["items"], dict) or len(doc["items"]) > 256):
            return None, "EVIDENCE_INVALID"
        if (doc["task"], doc["contract"], doc["snapshot"]) != (service.task, contract, snapshot):
            return None, "EVIDENCE_SCOPE_MISMATCH"
        start, end = _time(doc["observed_at"]), _time(doc["expires_at"])
        if not start <= now < end or end - start > timedelta(days=1):
            return None, "EVIDENCE_STALE"
        return doc, None
    except (OSError, ValueError, RecursionError, OverflowError):
        return None, "EVIDENCE_INVALID"


def _prerequisites(spec, requirements, observation, environment, snapshot):
    if not isinstance(observation, dict):
        return ["ITEM_EVIDENCE_MISSING"]
    if (observation.keys() - {"account", "fixture", "service_identity", "component_identities"}
            or ("component_identities" in observation and spec.get("target_mode") != "external-service")):
        return ["ITEM_EVIDENCE_INVALID"]
    issues = []
    if spec.get("target_mode") == "external-service":
        binding = spec.get("service_binding")
        expected = expected_service_identity(binding, snapshot) if binding else {}
        # Offline observations also require a scoped environment for legacy bindings.
        expected.setdefault("environment", environment)
        if binding and "component_set" in binding:
            actual = observation.get("component_identities")
            if ("service_identity" in observation or actual != expected["members"]
                    or binding["component_set"]["target_snapshot"] != snapshot):
                issues.append("SERVICE_SCOPE_UNVERIFIED")
        elif not binding or "component_identities" in observation or observation.get("service_identity") != expected:
            issues.append("SERVICE_SCOPE_UNVERIFIED")
    if "role" in requirements:
        account = observation.get("account")
        if not isinstance(account, dict) or account.keys() != {"available", "role", "jurisdiction"} or account["available"] is not True:
            issues.append("ACCOUNT_UNVERIFIED")
        else:
            if account["role"] != requirements["role"]:
                issues.append("ROLE_MISMATCH")
            if account["jurisdiction"] != requirements["jurisdiction"]:
                issues.append("JURISDICTION_MISMATCH")
    if "fixture" in requirements:
        fixture = observation.get("fixture")
        if (not isinstance(fixture, dict) or fixture.keys() != {"id", "synthetic", "isolated", "available"}
                or fixture["id"] != requirements["fixture"] or fixture["available"] is not True):
            issues.append("FIXTURE_UNVERIFIED")
        elif fixture["synthetic"] is not True or fixture["isolated"] is not True:
            issues.append("FIXTURE_NOT_ISOLATED_SYNTHETIC")
    return issues


_HINTS = {
    "PRINT_RENDERER_UNAVAILABLE": "Install the reviewed Poppler PDF tools on the QA host (native print jobs also require pdftotext).",
    "PRINT_TOOLCHAIN_CHANGED": "Review the changed native print tools before submitting this print workflow.",
    "DESIGN_SOURCE_REQUIRED": "Select the user's original instructions and approved design reference; then revise the checklist.",
    "DESIGN_BROWSER_UNAVAILABLE": "Install the design extra in the selected runner and provision its Chromium.",
    "HISTORY_UNAVAILABLE": "Select an existing registered history.",
    "UNKNOWN_CONTRACT": "Register the operator-reviewed checklist for this task.",
    "HISTORY_BUSY": "Inspect again after the concurrent history change finishes.",
    "PREFLIGHT_HISTORY_LIMIT": "Review the selected history size; the private read snapshot is limited to 256 MiB.",
    "SNAPSHOT_ALREADY_SUBMITTED": "Read the existing submission with status.",
    "PREVIOUS_SNAPSHOT": "Inspect the existing run and the reviewed repair lineage.",
    "REQUEST_BUDGET": "Review request usage with the operator.",
    "CALL_BUDGET": "Review reserved checker calls and the scope with the operator.",
    "REVISION_LIMIT": "Review the remaining repair allowance and prior results.",
    "TIME_BUDGET": "Review time-budget and any explicit operator amendment before submitting.",
    "PREREQUISITES_UNDECLARED": "Declare the item's prerequisites in the reviewed operator configuration.",
    "UNKNOWN_PREREQUISITE_ITEM": "Match every policy item to the registered checklist.",
    "EVIDENCE_PATH_UNSAFE": "Select an unlinked operator evidence file outside the QA inputs.",
    "EVIDENCE_STALE": "Refresh the scoped operator attestation with current observation and expiry times.",
    "EVIDENCE_SCOPE_MISMATCH": "Obtain evidence for this task, contract and submitted snapshot.",
    "SERVICE_SCOPE_UNVERIFIED": "Verify the service, environment, release and any selected instance in the trusted observation.",
    "ROLE_MISMATCH": "Review the observed account role for this item.",
    "JURISDICTION_MISMATCH": "Review the observed account jurisdiction for this item.",
    "FIXTURE_NOT_ISOLATED_SYNTHETIC": "Confirm that the fixture is both synthetic and isolated.",
}


def _hint(code):
    if code in _HINTS:
        return _HINTS[code]
    if any(token in code for token in ("EVIDENCE", "ACCOUNT", "FIXTURE")):
        return "Obtain a current scoped attestation from the operator's trusted source."
    return "Review the checker configuration, registered criteria and history before submission."


def _inspect(service, now):
    contract, frozen = service.history.contract(service.task)
    snapshot, current_issue = service._current(frozen)
    items = frozen["checklist"]["items"]
    policy = service.config.get("preflight")
    requirements = policy["requirements"] if policy else {}
    global_issues = []
    if current_issue:
        global_issues.append(current_issue)
    if not items:
        global_issues.append("NO_CHECKS")
    suppressed = frozen.get("design_scope", {}).get("suppressed_items", [])
    if set(requirements) - {item["id"] for item in [*items, *suppressed]}:
        global_issues.append("UNKNOWN_PREREQUISITE_ITEM")
    budget = None
    unsupported = {}
    if not current_issue:
        cases, unsupported = service._plan(frozen)
        calls, seconds = service._reservation(cases, frozen)
        budget, reservation_issues = service.history.preview_reservation(
            service.task, contract, snapshot, calls=calls, seconds=seconds)
        global_issues.extend(reservation_issues)

    evidence, evidence_issue = None, None
    if policy and snapshot:
        evidence, evidence_issue = _read_evidence(service, policy, contract, snapshot, now)
    print_items = {group["id"] for group in frozen.get("design_requirements", ())
                   if any(state["kind"] == "a4" for state in group["states"])}
    print_tools = frozen["criteria"].get("design_runtime", {}).get("modules", {}).get("pdf_tools", {})
    native_print_items = {control["parent"] for case in frozen.get("design_cases", ())
                          for control in case.get("control_contracts", ())
                          if control["target"].get("outcome",{}).get("kind")=="print_job"}
    native_print_issue = None
    if native_print_items:
        from . import control_print
        observed_tools=control_print.tools_identity()
        if not all(observed_tools.get(key) for key in ("pdfinfo","pdftotext","pdftoppm")):
            native_print_issue="PRINT_RENDERER_UNAVAILABLE"
        elif observed_tools!=frozen.get("print_tools"):
            native_print_issue="PRINT_TOOLCHAIN_CHANGED"
    rows = []
    for item in items:
        key = item["id"]
        spec = service.specs.get(item["checker"], {})
        mode = spec.get("target_mode", "unknown")
        issues = [unsupported[key]] if key in unsupported else []
        if item["checker"] == "gargli-design" and importlib.util.find_spec("playwright") is None:
            issues.append("DESIGN_BROWSER_UNAVAILABLE")
        if key in print_items and not all(print_tools.get(tool) for tool in ("pdfinfo", "pdftoppm")):
            issues.append("PRINT_RENDERER_UNAVAILABLE")
        if key in native_print_items and native_print_issue and native_print_issue not in issues:
            issues.append(native_print_issue)
        req = requirements.get(key)
        if mode == "external-service" and req is None:
            issues.append("PREREQUISITES_UNDECLARED")
        elif snapshot and (req or mode == "external-service"):
            if evidence_issue:
                issues.append(evidence_issue)
            else:
                obs = evidence["items"].get(key) if evidence else None
                issues.extend(_prerequisites(spec, req, obs, service.config["environment"], snapshot))
        rows.append({"id": key, "target_mode": mode, "ready": not issues and not global_issues,
                     "issues": issues})
    issue_codes = sorted(set(global_issues) | {code for row in rows for code in row["issues"]})
    reference = ({field: evidence[field] for field in ("source_digest", "observed_at", "expires_at")}
                 if evidence else None)
    return {**({"design_scope": frozen["design_scope"]} if "design_scope" in frozen else {}),
            "ready": not issue_codes, "evidence_reference": reference, "observation_scope": "offline_advisory", "contract": contract,
            "snapshot": snapshot, "budget": budget, "items": rows, "issues": global_issues,
            "remediation": {code: _hint(code) for code in issue_codes}}


def inspect_readiness(config_path, state_path, *, expected_config_digest=None):
    """Inspect the next fresh reservation without connecting to a service or invoking a checker."""
    try:
        state = Path(state_path).absolute()
        with readonly_history_copy(state) as copied:
            service = Service(config_path, copied, readonly=True)
            if any(state.resolve().is_relative_to(service.root / p)
                   for p in service.config["baseline"] + service.config["target"]):
                raise HistoryError("HISTORY_IN_INPUTS")
            digest = inputs.digest(service.config)
            if expected_config_digest is not None and expected_config_digest != digest:
                raise HistoryError("CONFIG_CHANGED")
            result = _inspect(service, datetime.now(timezone.utc))
            if result.get("snapshot"):
                _, frozen = service.history.contract(service.task)
                current, issue = service._current(frozen)
                if issue or current != result["snapshot"]:
                    raise HistoryError(issue or "TARGET_CHANGED")
            if inputs.digest(inputs.load(service.path)) != digest:
                raise HistoryError("CONFIG_CHANGED")
            return result
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, RecursionError) as exc:
        code = exc.code if isinstance(exc, HistoryError) else "PREFLIGHT_INPUT_UNAVAILABLE"
        return {"ready": False, "observation_scope": "offline_advisory", "issues": [code],
                "items": [], "budget": None, "remediation": {code: _hint(code)}}
