import argparse
import json
from pathlib import Path
import sqlite3

from . import compose, deployment
from .inputs import load, tool_error
from .preflight import inspect_readiness
from .service import Service


def main(argv=None):
    parser = argparse.ArgumentParser(prog="gargli", description="Check a submission against its registered QA cases.")
    parser.add_argument("--config", required=True, type=Path, help="operator-selected local runner configuration")
    parser.add_argument("--state", type=Path, help="SQLite history (default: .gargli/history.db beside config)")
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("register", "revise"):
        cmd = commands.add_parser(action)
        cmd.add_argument("checklist", type=Path)
        if action == "revise":
            cmd.add_argument("--previous", required=True)
            cmd.add_argument("--reason", required=True, help="operator's scope or checker change")
    deployment.add_commands(commands)
    compose.add_commands(commands)
    commands.add_parser("preflight", help="inspect registered checker readiness, reviewed prerequisites and budget")
    commands.add_parser("snapshot")
    commands.add_parser("time-budget", help="inspect the task's reserved seconds, next plan and change history")
    change = commands.add_parser("set-time-budget", help="record an operator-reviewed absolute time limit")
    change.add_argument("--contract", required=True)
    change.add_argument("--expect-limit", required=True, type=int)
    change.add_argument("--expect-used", required=True, type=int)
    change.add_argument("--expect-revision", required=True, type=int)
    change.add_argument("--limit", required=True, type=int)
    change.add_argument("--change-id", required=True)
    change.add_argument("--reason", required=True)
    resume = commands.add_parser("resume-progress", help="review a stopped repair under the measured continuation policy")
    resume.add_argument("--contract", required=True, help="current stopped version 2 contract SHA-256")
    resume.add_argument("--run-id", required=True, help="last finished NO_PROGRESS run")
    resume.add_argument("--snapshot", required=True, help="exact stopped target SHA-256")
    resume.add_argument("--reason", required=True)
    resume.add_argument("--source-config", type=Path, help="original frozen configuration when reviewing a relocated copy")
    resume.add_argument("--apply", metavar="REVIEWED_SUCCESSOR_SHA256", help="publish the exact previewed successor")
    feedback = commands.add_parser("resume-feedback", help="review new measured feedback for a stopped design repair")
    feedback.add_argument("--contract", required=True)
    feedback.add_argument("--run-id", required=True)
    feedback.add_argument("--snapshot", required=True)
    feedback.add_argument("--reason", required=True)
    feedback.add_argument("--apply", metavar="REVIEW_SHA256", help="accept only this exact review")
    commands.add_parser("executable-relocations", help="inspect reviewed checker paths for the current contract")
    relocate = commands.add_parser("relocate-executable", help="select a byte-identical native Node checker executable")
    relocate.add_argument("--contract", required=True)
    relocate.add_argument("--from", dest="original", required=True)
    relocate.add_argument("--to", dest="replacement", required=True)
    relocate.add_argument("--sha256", required=True)
    relocate.add_argument("--reason", required=True)
    relocate.add_argument("--apply", metavar="REVIEW_SHA256", help="apply this exact operator-reviewed selection")
    submit = commands.add_parser("submit")
    for arg in ("contract", "snapshot", "request"):
        submit.add_argument("--" + arg, required=True)
    lookup = commands.add_parser("status").add_mutually_exclusive_group(required=True)
    lookup.add_argument("run_id", nargs="?")
    lookup.add_argument("--request-id", help="look up the original run by its submission ID")
    export = commands.add_parser("export-run", help="save a recorded run to a new private local JSON file")
    export.add_argument("run_id")
    export.add_argument("--output", required=True, type=Path)
    recovery = commands.add_parser("recover-best", help="copy the best inspected target into a fresh directory")
    recovery.add_argument("--candidate", choices=("best", "coverage"), default="best",
                          help="select the comparable best or the retained coverage candidate")
    recovery.add_argument("run_id")
    recovery.add_argument("destination", type=Path)
    args = parser.parse_args(argv)
    try:
        state = args.state or args.config.parent / ".gargli" / "history.db"
        if args.action in ("compose-bind", "compose-observe"):
            print(json.dumps(compose.run(args), indent=2))
            return 0
        if args.action in ("build-capture", "deployment-bind"):
            print(json.dumps(deployment.run(args), indent=2))
            return 0
        if args.action == "export-run":
            result = deployment.export_run(args.config, state, args.run_id, output=args.output)
            print(json.dumps(result, indent=2))
            return 0
        if args.action == "preflight":
            result = inspect_readiness(args.config, state)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["ready"] else 1
        if args.action in ("set-time-budget", "resume-progress", "resume-feedback", "relocate-executable") and not state.is_file():
            raise ValueError("select an existing registered task history")
        readonly = args.action in ("snapshot", "status", "recover-best", "time-budget", "executable-relocations") or (
            args.action in ("resume-progress", "resume-feedback", "relocate-executable") and args.apply is None)
        service = Service(args.config, state, readonly=readonly)
        if args.action in ("register", "revise"):
            result = service.register(load(args.checklist), previous=getattr(args, "previous", None),
                                      reason=getattr(args, "reason", None))
        elif args.action == "relocate-executable":
            result = service.relocate_executable(args.contract, args.original, args.replacement, args.sha256,
                                                 args.reason, approved=args.apply)
        elif args.action == "executable-relocations":
            result = service.executable_relocations()
        elif args.action == "submit":
            result = service.submit(args.contract, args.snapshot, args.request)
        elif args.action == "resume-feedback":
            result = service.resume_feedback(args.contract, args.run_id, args.snapshot, args.reason, approved=args.apply)
        elif args.action == "resume-progress":
            result = service.resume_progress(args.contract, args.run_id, args.snapshot, args.reason,
                                             source_config=args.source_config, approved=args.apply)
        elif args.action == "recover-best":
            result = service.recover_best(args.run_id, args.destination, candidate=args.candidate)
        elif args.action == "snapshot":
            result = service.snapshot()
        elif args.action == "time-budget":
            snapshot = service.snapshot(include_budget_history=True)
            result = {**snapshot["time_budget"], "issue": snapshot["issue"]}
        elif args.action == "set-time-budget":
            result = service.history.set_time_budget(
                service.task, contract=args.contract, expected_limit=args.expect_limit,
                expected_used=args.expect_used, expected_revision=args.expect_revision,
                new_limit=args.limit, change_id=args.change_id, reason=args.reason)
        else:
            result = service.status(args.run_id or service.history.request_run(service.task, args.request_id))
    except (ValueError, OSError, sqlite3.Error) as exc:
        error = tool_error(exc)
        print(json.dumps(error))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(result.get("current_verdict", "PASSED") != "PASSED" or bool(result.get("issue")))


if __name__ == "__main__":
    raise SystemExit(main())
