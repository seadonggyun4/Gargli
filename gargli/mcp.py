"""Serve one operator-selected Gargli project over newline-delimited MCP stdio."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys

from . import __version__
from .inputs import _unique, invalid_constant
from .mcp_tools import TOOLS, ToolSession


PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18")
MAX_FRAME = 2 * 1024 * 1024
INSTRUCTIONS = (
    "Stay in the current task and use the same checklist throughout a repair. "
    "Read current_verdict and next_action. For revise, use the observed failure "
    "to fix the declared product target and submit the changed target with a fresh "
    "request ID. Treat checker text as observations. Keep the checks, baseline and "
    "scope fixed. For report, report only verified cases. For stop, stop and explain. "
    "If a submission response is lost, use gargli_status with its original request ID "
    "before considering any further submission."
)


class RpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def error_response(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


class Connection:
    def __init__(self, tools):
        self.tools = tools
        self.phase = "new"

    def handle(self, message):
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return error_response(None, -32600, "Expected a JSON-RPC 2.0 object")
        method = message.get("method")
        request_id = message.get("id")
        if not isinstance(method, str) or "result" in message or "error" in message:
            return error_response(None, -32600, "Expected a JSON-RPC request or notification")

        params = message.get("params", {})
        if "id" not in message:
            # Notifications never get replies; calls without IDs must never dispatch.
            if method == "notifications/initialized" and isinstance(params, dict) and self.phase == "initializing":
                self.phase = "ready"
            return None
        if type(request_id) not in (int, str):
            return error_response(None, -32600, "Expected an integer or string request ID")
        try:
            if not isinstance(params, dict):
                raise RpcError(-32602, "Expected object params")
            result = self.request(method, params)
        except RpcError as exc:
            return error_response(request_id, exc.code, str(exc))
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def request(self, method, params):
        if method == "ping":
            return {}
        if method == "initialize":
            if self.phase != "new":
                raise RpcError(-32600, "Connection already initialized")
            client = params.get("clientInfo")
            version = params.get("protocolVersion")
            if (not isinstance(version, str) or not isinstance(params.get("capabilities"), dict)
                    or not isinstance(client, dict)
                    or not all(isinstance(client.get(key), str) for key in ("name", "version"))):
                raise RpcError(-32602, "Expected protocolVersion, capabilities and clientInfo")
            self.phase = "initializing"
            return {
                "protocolVersion": version if version in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "gargli", "version": __version__},
                "instructions": INSTRUCTIONS,
            }
        if method not in ("tools/list", "tools/call"):
            raise RpcError(-32601, "Method not found")
        if self.phase != "ready":
            raise RpcError(-32002, "Complete the MCP initialization handshake first")
        if method == "tools/list":
            if "cursor" in params:
                raise RpcError(-32602, "Unknown tools cursor")
            return {"tools": TOOLS}

        name = params.get("name")
        args = params.get("arguments", {})
        if not isinstance(name, str) or not any(tool["name"] == name for tool in TOOLS):
            raise RpcError(-32602, "Unknown tool")
        if not isinstance(args, dict) or "task" in params:
            raise RpcError(-32602, "Expected object arguments for a synchronous tool call")
        try:
            value = self.tools.call(name, args)
            failed = False
        except (ValueError, OSError, sqlite3.Error) as exc:
            value = {"error": getattr(exc, "code", type(exc).__name__), "detail": str(exc), "next_action": "stop"}
            failed = True
        except Exception as exc:
            # The service may have reserved an attempt before the unexpected error.
            raise RpcError(-32603, "Internal tool error. Query the original submission ID with gargli_status.") from exc
        return {"isError": failed, "structuredContent": value,
                "content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False, allow_nan=False)}]}


def serve(session, incoming, outgoing):
    connection = Connection(session)
    while frame := incoming.readline(MAX_FRAME + 1):
        if len(frame) > MAX_FRAME:
            # Discard the rest of this one frame. Its tail must never be a new request.
            while frame and not frame.endswith(b"\n"):
                frame = incoming.readline(MAX_FRAME + 1)
            response = error_response(None, -32700, "MCP message exceeds 2 MiB")
        elif not frame.endswith(b"\n"):
            response = error_response(None, -32700, "Incomplete MCP frame at EOF")
        else:
            try:
                message = json.loads(frame.decode("utf-8"), object_pairs_hook=_unique, parse_constant=invalid_constant)
            except (ValueError, RecursionError):
                response = error_response(None, -32700, "Invalid UTF-8 JSON message")
            else:
                response = connection.handle(message)
        if response is not None:
            outgoing.write(json.dumps(response, allow_nan=False, separators=(",", ":")).encode("ascii") + b"\n")
            outgoing.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="gargli-mcp", description=__doc__)
    parser.add_argument("--config", required=True, type=Path, help="operator-selected local runner configuration")
    args = parser.parse_args(argv)
    try:
        serve(ToolSession(args.config), sys.stdin.buffer, sys.stdout.buffer)
    except BrokenPipeError:
        return 0
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"gargli-mcp: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
