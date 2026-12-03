"""Bind the Gargli plugin to one explicitly selected Gargli configuration."""

import argparse
import os
from pathlib import Path
import sys
import tempfile


CLIENTS = ("codex", "claude-code")


def selector(client):
    return Path.home() / ".config" / "gargli" / client / "config-path"


def checked_path(value):
    path = Path(value)
    if not path.is_absolute() or "\n" in value or "\r" in value:
        raise ValueError("choose a single absolute path to the reviewed Gargli configuration")
    if path.is_symlink() or not path.is_file():
        raise ValueError("the selected Gargli configuration must be a regular file")
    return path.resolve(strict=True)


def selection(client):
    if "GARGLI_CONFIG" in os.environ:
        return checked_path(os.environ["GARGLI_CONFIG"])
    record = selector(client)
    if record.is_symlink():
        raise ValueError("the Gargli selection record must be a regular file")
    if not record.exists():
        return None
    if not record.is_file() or record.stat().st_size > 8192:
        raise ValueError("invalid Gargli configuration selection")
    return checked_path(record.read_text(encoding="utf-8").removesuffix("\n"))


def save(client, path):
    record = selector(client)
    record.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=record.parent, delete=False) as staged:
        try:
            staged.write(str(path) + "\n")
            staged.close()
            os.replace(staged.name, record)
        finally:
            Path(staged.name).unlink(missing_ok=True)


def selected_session(client):
    # Keep the standalone select and clear commands independent of the runtime.
    from gargli.mcp_tools import ToolSession

    path = selection(client)

    def check_selection():
        if selection(client) != path:
            raise ValueError("Gargli project selection changed; reconnect the plugin")

    if path is None:
        class Unselected:
            def call(self, name, arguments):
                check_selection()
                raise ValueError("select a reviewed Gargli configuration with gargli-setup and reconnect")

        return Unselected()

    class BoundSession(ToolSession):
        # Preserve the native evidence and resume path used by the MCP transport.
        def call(self, name, arguments):
            check_selection()
            return super().call(name, arguments)

        def resumed_result(self, value):
            check_selection()
            return super().resumed_result(value)

    return BoundSession(path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("serve", "select", "clear"):
        sub = commands.add_parser(command)
        sub.add_argument("--client", required=True, choices=CLIENTS)
        if command == "select":
            sub.add_argument("--config", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            from gargli.mcp import serve

            serve(selected_session(args.client), sys.stdin.buffer, sys.stdout.buffer)
        else:
            if "GARGLI_CONFIG" in os.environ:
                raise ValueError("unset GARGLI_CONFIG before changing the saved client selection")
            if args.command == "select":
                save(args.client, checked_path(args.config))
            else:
                selector(args.client).unlink(missing_ok=True)
    except BrokenPipeError:
        return 0
    except (OSError, ValueError) as exc:
        print(f"gargli plugin: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
