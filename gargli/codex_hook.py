"""Opt-in Codex Stop hook for an implementation session and an exact registered contract."""

import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys

from . import inputs
from .service import Service


def _notice(message):
    return {"systemMessage": "Gargli: " + message}


def _time_budget_notice(budget):
    return _notice(f"QA stopped (TIME_BUDGET). A fresh submission needs {budget['required_seconds']} "
                   f"reserved seconds and {budget['remaining_seconds']} remain. Report the blocker to the operator.")


def _claim(service, contract, run_id, category, session):
    """Only one continuation per contract/run/category, even across turns and sessions."""
    directory = service.history.path.parent / "codex-stop"
    if directory.parent.is_symlink():
        raise ValueError("unexpected hook state location")
    for name in service.config["target"] + service.config["baseline"]:
        selected = (service.root / name).resolve()
        if directory.is_relative_to(selected) or selected.is_relative_to(directory):
            raise ValueError("hook state overlaps QA inventory")
    directory.mkdir(mode=0o700, exist_ok=True)
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory_fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError("hook state directory must be private")
        # Target bytes and turn/session IDs cannot purchase more nudges. Only
        # a new QA reservation can produce new run keys within the lineage cap.
        key = inputs.digest([contract, run_id, category])
        try:
            fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=directory_fd)
        except FileExistsError:
            return False
        with os.fdopen(fd, "w", encoding="ascii") as marker:
            marker.write(inputs.digest(session))
            marker.flush()
            os.fsync(marker.fileno())
        os.fsync(directory_fd)
        return True
    finally:
        os.close(directory_fd)


def stop_response(event, config_path, contract):
    """Inspect QA through the read-only service. Never run a checker or repair a target."""
    if not isinstance(event, dict):
        raise ValueError("invalid hook event")
    if event.get("hook_event_name") != "Stop" or event.get("permission_mode") == "plan":
        return {}
    cwd, session = event.get("cwd"), event.get("session_id")
    if (not isinstance(cwd, str) or not Path(cwd).is_absolute()
            or not isinstance(session, str) or not 0 < len(session) <= 256):
        raise ValueError("invalid hook context")
    config_path = Path(config_path)
    if not config_path.is_absolute() or not re.fullmatch(r"[a-f0-9]{64}", contract):
        raise ValueError("select an absolute operator config and exact contract digest")

    _, root, _ = inputs.settings(config_path)
    if Path(cwd).resolve(strict=True) != root:
        return {}
    service = Service(config_path, config_path.parent / ".gargli" / "history.db", readonly=True)
    head, frozen = service.history.contract(service.task)
    if head != contract or service.root != root:
        return _notice("Selected QA contract or project changed. Review the selection.")
    latest = service.history.latest(service.task, contract)
    run_id = latest["run_id"] if latest else None
    limit = len(frozen["checklist"]["items"])
    if not limit:
        return _notice("No registered QA items. Review the checklist.")
    if latest:
        status = service.status(run_id)
        cause = status["lineage_stop_reason"] or status["stop_reason"]
        if status.get("current_issue") == "DESIGN_SOURCE_REQUIRED":
            return _notice("UI completion requires the original design sources. Report the missing coverage.")
        if cause == "TIME_BUDGET" and status["time_budget"]["required_seconds"] is not None:
            return _time_budget_notice(status["time_budget"])
        if cause or status["state"] != "FINISHED":
            code = cause if isinstance(cause, str) and re.fullmatch(r"[A-Z_]{1,64}", cause) else "UNRESOLVED"
            return _notice(f"QA stopped ({code}). Report the blocker. Do not replay the submission.")
        if status["next_action"] == "report" and status["current_verdict"] == "PASSED":
            if status["result"].get("service_observation_scope") == "during_run_only":
                return _notice(f"Verified {limit}/{limit} registered QA items during run {run_id}. "
                               "Report external results for the recorded deployment and inspection time.")
            return _notice(f"Verified {limit}/{limit} registered QA items on the current snapshot.")
        if status["time_budget"]["shortfall_seconds"]:
            return _time_budget_notice(status["time_budget"])
        recovery = status.get("snapshot_recovery")
        if (status["next_action"] == "resubmit_stable_snapshot" and status["current_verdict"] == "STALE"
                and recovery and recovery["run_id"] == run_id):
            category = "snapshot-recovery"
            reason = (f"Target files changed during completed run {run_id}. Its scores are stale. "
                      "Finish pending edits and builds. Continue only if current status still provides "
                      f"snapshot_recovery for run {run_id} and snapshot {recovery['snapshot']}.")
        elif (status.get("result") or {}).get("verdict") == "STALE":
            return _notice("The recorded run is stale and has no current recovery. Report the blocker.")
        elif status["current_issue"] == "TARGET_CHANGED" and status["remaining_revisions"] > 0:
            category = "submit"
            reason = "The product has changed since the last QA run."
        elif status["next_action"] == "revise" and status["current_verdict"] == "CHANGES_REQUIRED":
            category = "repair"
            passed = sum(row["status"] == "PASS" for row in status["result"]["items"])
            reason = (f"{passed}/{limit} registered QA items passed. Read gargli_status for run_id "
                      f"{run_id}, then address repair_guidance.repair_priority's item and failing axis first "
                      "when present. Use its measured locations and preserve protect_items and keyboard access.")
        else:
            return _notice("QA cannot continue automatically. Inspect its current status and report the blocker.")
    else:
        snapshot = service.snapshot()
        if snapshot["contract"] != contract or snapshot["issue"] or not snapshot["snapshot"]:
            return _notice("The selected QA contract or target is unavailable for submission.")
        budget = snapshot["time_budget"]
        cause = snapshot["lineage_stop_reason"]
        if cause == "TIME_BUDGET" or (not cause and budget["shortfall_seconds"]):
            return _time_budget_notice(budget)
        if cause:
            return _notice("The QA lineage has an unresolved stop. Inspect its status before proceeding.")
        resume = snapshot.get("repair_resume")
        if resume:
            run_id = resume["run_id"]
            if resume["next_action"] == "revise":
                category = "repair"
                reason = ("This task resumed from a measured QA run. Read gargli_status with no arguments "
                          "for its repair_guidance. Address repair_priority's item and failing axis first "
                          "when present, then repair the product and preserve verified behavior before submitting.")
            elif resume["next_action"] == "submit":
                category, reason = "submit", "The target has changed since the reviewed repair resumed."
            else:
                return _notice("The reviewed repair cannot continue. Report the blocker.")
        else:
            category = "submit"
            reason = f"The implementation has no QA run for its {limit} registered items."

    if not _claim(service, contract, run_id, category, session):
        return _notice("The previous QA continuation has no new evidence. Report the incomplete verification.")
    # MCP independently checks freshness and request identity before dispatch.
    return {"decision": "block", "reason": (
        f"Gargli: {reason} Read gargli_status with no arguments. Only if it still returns "
        f"contract {contract} and a current snapshot, submit the changed or first snapshot "
        "through gargli_submit with a fresh request_id. Finish editing and building before calling it. "
        "Run it alone and await the receipt before modifying the target. Keep criteria, checker and scope fixed. "
        "Follow next_action; if blocked, report the reason. For an uncertain submission read "
        "its original request_id and stop. Respect user interruptions and tool permissions."
    )}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--contract", required=True)
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.buffer.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("oversized hook event")
        event = json.loads(raw, object_pairs_hook=inputs._unique, parse_constant=inputs.invalid_constant)
        response = stop_response(event, args.config, args.contract)
    except (ValueError, OSError, sqlite3.Error, RecursionError):
        response = _notice("QA status could not be verified. Review the hook configuration and stored history.")
    print(json.dumps(response, ensure_ascii=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
