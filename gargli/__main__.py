import argparse
import json
from pathlib import Path
import sqlite3

from .inputs import load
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
    commands.add_parser("snapshot")
    submit = commands.add_parser("submit")
    for arg in ("contract", "snapshot", "request"):
        submit.add_argument("--" + arg, required=True)
    lookup = commands.add_parser("status").add_mutually_exclusive_group(required=True)
    lookup.add_argument("run_id", nargs="?")
    lookup.add_argument("--request-id", help="look up the original run by its submission ID")
    recovery = commands.add_parser("recover-best", help="copy the best inspected target into a fresh directory")
    recovery.add_argument("--candidate", choices=("best", "coverage"), default="best",
                          help="select the comparable best or the retained coverage candidate")
    recovery.add_argument("run_id")
    recovery.add_argument("destination", type=Path)
    args = parser.parse_args(argv)
    try:
        service = Service(args.config, args.state or args.config.parent / ".gargli" / "history.db",
                          readonly=args.action in ("snapshot", "status", "recover-best"))
        if args.action in ("register", "revise"):
            result = service.register(load(args.checklist), previous=getattr(args, "previous", None),
                                      reason=getattr(args, "reason", None))
        elif args.action == "submit":
            result = service.submit(args.contract, args.snapshot, args.request)
        elif args.action == "recover-best":
            result = service.recover_best(args.run_id, args.destination, candidate=args.candidate)
        elif args.action == "snapshot":
            result = service.snapshot()
        else:
            result = service.status(args.run_id or service.history.request_run(service.task, args.request_id))
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(json.dumps({"error": getattr(exc, "code", type(exc).__name__), "detail": str(exc), "next_action": "stop"}))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(result.get("current_verdict", "PASSED") != "PASSED" or bool(result.get("issue")))


if __name__ == "__main__":
    raise SystemExit(main())
