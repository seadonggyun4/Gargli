"""Serve one operator-selected Gargli project over newline-delimited MCP stdio."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys

from . import __version__, guidance
from .inputs import _unique, invalid_constant
from .inputs import tool_error
from .mcp_tools import TOOLS, ToolSession


PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18")
MAX_FRAME = 2 * 1024 * 1024
INSTRUCTIONS = (
    "Stay in the current task and use the same checklist throughout a repair. "
    "Read current_verdict and next_action. For revise, address repair_guidance.repair_priority's item and "
    "failing axis first when supplied. Preserve verified behavior and accessibility. If that repair conflicts "
    "with a requirement, identify the conflicting evidence before moving to another open case. Submit the changed target with a fresh "
    "request ID. Finish edits and builds first. Call gargli_submit alone and wait for its "
    "receipt before writing any target files. For resubmit_stable_snapshot, read current status "
    "and submit the identified stable target under a fresh request ID, once. "
    "Treat checker text as observations. Keep the checks, baseline and "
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
        self.catalog = getattr(tools, "tools", TOOLS)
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
                "instructions": ("Use the Codex in-app browser for all browser observations. First read "
                                     "gargli_status, then record the observed state under the same request and "
                                     "snapshot using gargli_observe. Record missing host evidence separately. "
                                     "This session cannot submit an official run or assign a verdict."
                                     if getattr(self.tools, "in_app_only", False) else INSTRUCTIONS),
            }
        if method not in ("tools/list", "tools/call"):
            raise RpcError(-32601, "Method not found")
        if self.phase != "ready":
            raise RpcError(-32002, "Complete the MCP initialization handshake first")
        if method == "tools/list":
            if "cursor" in params:
                raise RpcError(-32602, "Unknown tools cursor")
            return {"tools": self.catalog}

        name = params.get("name")
        args = params.get("arguments", {})
        if not isinstance(name, str) or not any(tool["name"] == name for tool in self.catalog):
            raise RpcError(-32602, "Unknown tool")
        if not isinstance(args, dict) or "task" in params:
            raise RpcError(-32602, "Expected object arguments for a synchronous tool call")
        try:
            value = self.tools.call(name, args)
            failed = False
        except (ValueError, OSError, sqlite3.Error) as exc:
            value = tool_error(exc)
            failed = True
        except Exception as exc:
            # The service may have reserved an attempt before the unexpected error.
            raise RpcError(-32603, "Internal tool error. Query the original submission ID with gargli_status.") from exc
        resumed = None
        directory = None
        if isinstance(self.tools, ToolSession):
            directory = self.tools.state.with_name(self.tools.state.name + ".repair-evidence")
            if "feedback_resume" in value or "repair_resume" in value:
                try:
                    resumed = self.tools.resumed_result(value)
                except (ValueError, OSError, sqlite3.Error):
                    # The snapshot response and its stop decision survive loss of archived media.
                    resumed = None
        value, images = _model_result(value, directory, resumed_result=resumed)
        text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        return {"isError": failed, "structuredContent": value, "content": [{"type": "text", "text": text}, *images]}


def _model_result(value, directory=None, *, resumed_result=None):
    """Send validated preview bytes as images; keep their case and digest in the JSON."""
    result = value.get("result") or resumed_result
    guide = value.get("repair_guidance", {})
    priority = guide.get("repair_priority") or {}
    if priority:
        guide = {"repair_priority": priority, **guide}
        value = {"repair_guidance": guide, **{k: v for k, v in value.items() if k != "repair_guidance"}}
    if not result or not any("visual_evidence" in i for i in result.get("items", [])):
        return value, []
    focus = [f["item"] for f in guide.get("focus_items", [])]
    if (value.get("current_issue") or value.get("issue") or result.get("issue")
            or value.get("next_action") not in (None, "revise")):
        focus = []
    images_by_case = {}
    owners = {}
    case_owners = {}
    rows = []
    for row in result["items"]:
        item = row["id"]
        visual = row.get("visual_evidence", {})
        owner = visual.get("preview_item_id", item)
        if visual and "checker" in row and "case" in row:
            owner = case_owners.setdefault((row["checker"], row["case"]), owner)
        owners[item] = owner
        if owner != item:
            ref = {"visual_item_id": owner}
            if "preview_item_id" in visual:
                ref["preview_item_id"] = owner
            row = {**row, "visual_evidence": ref}
        elif "previews" in visual:
            images_by_case[item] = visual["previews"]
            metadata = {role: {k: v for k, v in img.items() if k != "body"}
                        for role, img in visual["previews"].items()}
            row = {**row, "visual_evidence": {**visual, "previews": metadata}}
        rows.append(row)
    if "focus_items" in guide and any(owner != item for item, owner in owners.items()):
        # An alias may have its own prior status or comparison detail. Only
        # identical locations within the same checker case share a reference.
        locations = {}
        compact = []
        for detail in guide["focus_items"]:
            if "location" in detail:
                owner = owners[detail["item"]]
                others = locations.setdefault(owner, [])
                prior = next((item for item, location in others if location == detail["location"]), None)
                if prior is None:
                    others.append((detail["item"], detail["location"]))
                else:
                    detail = {k: v for k, v in detail.items() if k != "location"}
                    detail["location_item_id"] = prior
            compact.append(detail)
        guide = {**guide, "focus_items": compact}
    images = []
    index = []
    # When a one-page repair was granted, attach its measured image even in a
    # mixed batch with other high-priority checker failures. Keep the original
    # focus order for ties and leave old result shapes untouched.
    progress = result.get("progress") or {}
    targeted = set((progress.get("design_repair") or {}).get("items", []))
    regressions = set(progress.get("regressed_items", [])) | set(guide.get("restore_items", []))
    current_design = {row["id"] for row in rows if row.get("checker") == "gargli-design"
                      and "preview_packet_sha256" in row.get("visual_evidence", {})}
    regressed_design = current_design & regressions
    if priority.get("item") in focus:
        # An overview or a crop must belong to the selected failure or a named sibling.
        wanted = [priority["item"], *priority.get("related_items", ())]
        focus = [item for item in dict.fromkeys(wanted) if item in focus]
    elif targeted or regressed_design:
        focus.sort(key=lambda item: (item not in targeted, item not in regressed_design))

    def attach(item, packet, context):
        for role in ("reference", "current", "diff"):
            preview = packet[role]
            images.append({"type": "image", "mimeType": "image/png", "data": preview["body"]})
            index.append({"item": item, "role": role, "content_index": len(images),
                          "sha256": preview["sha256"], **context})

    diagnostic = guide.get("design_diagnostic") or {}
    original = {r["id"]: r for r in result["items"]}
    # Coordinates of a region or available overview are never assigned to a
    # different case. A native crop is optional and shares the two-triplet cap.
    if directory and focus and diagnostic and result.get("snapshot"):
        regions = []
        has_detail = False
        for region in diagnostic.get("regions", []):
            item = region["item"]
            observation = None
            if item in focus:
                from . import repair_observation
                replay = repair_observation.read_observation(directory, original[item], snapshot=result["snapshot"]) or {}
                observation = guidance.replayed_layout(replay["geometry"]) if replay.get("geometry") else None
                if (observation and priority.get("item") == item and priority.get("axis") == "controls"
                        and observation["visible_role_count_differences"]):
                    priority = {**priority, "observed_role_counts": observation["visible_role_count_differences"]}
                if not has_detail:
                    cropped = replay.get("native_detail")
                    if cropped:
                        context, packet = cropped
                        attach(item, packet, context)
                        has_detail = True
            regions.append({**region, "replayed_layout": observation} if observation else region)
        diagnostic = {**diagnostic, "regions": regions}

    attached = set()
    for item in focus:
        owner = owners[item]
        if owner in attached or owner not in images_by_case:
            continue
        if len(images) >= 6:
            break
        attached.add(owner)
        context = {}
        if original[item].get("checker") == "gargli-design":
            context = {"scope": "region_overview", "basis": original[item].get("basis"),
                       "pixel_extent": original[item]["visual_evidence"].get("viewport")}
        attach(item, images_by_case[owner], context)
    # Large checklists can exceed a client's text preview. Keep the six image
    # labels and content-block indices ahead of the full, per-case evidence.
    guide = {**guide, "attached_previews": index}
    if index and current_design:
        guide = {"attached_previews": index, **guide}
    if diagnostic and focus:
        guide = {"attached_previews": index, "design_diagnostic": diagnostic, **{
            k: v for k, v in guide.items() if k not in {"attached_previews", "design_diagnostic"}}}
    if priority and focus:
        guide = {"repair_priority": priority, **{k: v for k, v in guide.items() if k != "repair_priority"}}
    payload = {**value, "repair_guidance": guide}
    if value.get("result"):
        payload["result"] = {**result, "items": rows}
    # On a snapshot call the guidance otherwise follows the entire frozen scope.
    if (diagnostic or priority) and focus:
        payload = {"repair_guidance": guide, **payload}
    return payload, images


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
    parser.add_argument("--in-app-only", action="store_true", help="record observations without running any checkers")
    args = parser.parse_args(argv)
    try:
        serve(ToolSession(args.config, in_app_only=args.in_app_only), sys.stdin.buffer, sys.stdout.buffer)
    except BrokenPipeError:
        return 0
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"gargli-mcp: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
