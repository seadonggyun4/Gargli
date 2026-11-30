"""Exercise the same stdio byte framing used by installed MCP clients."""

import io
import json
import unittest

from gargli.mcp import MAX_FRAME, serve


def rpc(method, params=None, *, id=None):
    message = {"jsonrpc": "2.0", "method": method}
    if id is not None:
        message["id"] = id
    if params is not None:
        message["params"] = params
    return message


def initialize(version="2025-11-25"):
    return rpc("initialize", {"protocolVersion": version, "capabilities": {},
                              "clientInfo": {"name": "test-client", "version": "local"}}, id="init")


class RecordedTools:
    def __init__(self):
        self.calls = []

    def call(self, name, args):
        self.calls.append((name, args))
        if args.get("invalid"):
            raise ValueError("Invalid checklist")
        if args.get("unsettled"):
            raise RuntimeError("fixture simulates loss after reservation")
        return {"current_verdict": "CHANGES_REQUIRED", "next_action": "revise"}


class ProtocolTests(unittest.TestCase):
    def exchange(self, *messages):
        self.tools = RecordedTools()
        wire = b"".join(x if isinstance(x, bytes) else json.dumps(x).encode() + b"\n" for x in messages)
        replies = io.BytesIO()
        serve(self.tools, io.BytesIO(wire), replies)
        return [json.loads(line) for line in replies.getvalue().splitlines()]

    def test_initialization_order_and_fixed_discovery(self):
        replies = self.exchange(rpc("tools/list", id=0), rpc("initialize", {}, id=1),
                                rpc("ping", id=2), initialize("unknown"),
                                rpc("tools/list", id=3), rpc("notifications/initialized"),
                                rpc("tools/list", id=4), rpc("tools/list", {"cursor": "old"}, id=5),
                                initialize(), rpc("server/discover", id=6))
        self.assertEqual([reply["id"] for reply in replies], [0, 1, 2, "init", 3, 4, 5, "init", 6])
        self.assertEqual([reply.get("error", {}).get("code") for reply in replies],
                         [-32002, -32602, None, None, -32002, None, -32602, -32600, -32601])
        self.assertEqual(replies[3]["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(replies[3]["result"]["capabilities"], {"tools": {}})
        self.assertEqual(sorted(t["name"] for t in replies[5]["result"]["tools"]),
                         ["gargli_register", "gargli_status", "gargli_submit"])
        self.assertEqual(self.tools.calls, [])
        self.assertEqual(self.exchange(initialize("2025-06-18"))[0]["result"]["protocolVersion"], "2025-06-18")

    def test_notifications_and_invalid_calls_never_dispatch(self):
        p = {"name": "gargli_submit", "arguments": {}}
        replies = self.exchange(initialize(), rpc("notifications/initialized"),
                                rpc("tools/call", p), rpc("notifications/cancelled", {"requestId": 7}),
                                rpc("tools/call", {**p, "arguments": []}, id=3),
                                rpc("tools/call", {"name": "unknown"}, id=4),
                                rpc("tools/call", {**p, "task": {}}, id=5),
                                {**rpc("tools/call", p), "id": False},
                                {**rpc("tools/call", p), "id": None})
        self.assertEqual([r["error"]["code"] for r in replies[1:]], [-32602, -32602, -32602, -32600, -32600])
        self.assertEqual(self.tools.calls, [])

    def test_machine_and_model_can_read_failure_without_replay(self):
        errors, result = self.exchange(
            initialize(), rpc("notifications/initialized"),
            rpc("tools/call", {"name": "gargli_register", "arguments": {"invalid": True}}, id=1),
            rpc("tools/call", {"name": "gargli_submit"}, id=2))[1:]
        self.assertTrue(errors["result"]["isError"])
        self.assertEqual(errors["result"]["structuredContent"]["next_action"], "stop")
        self.assertFalse(result["result"]["isError"])
        self.assertEqual(result["result"]["structuredContent"]["next_action"], "revise")
        for reply in (errors, result):
            self.assertEqual(json.loads(reply["result"]["content"][0]["text"]), reply["result"]["structuredContent"])
        self.assertEqual(self.tools.calls, [("gargli_register", {"invalid": True}), ("gargli_submit", {})])

    def test_unexpected_service_error_does_not_repeat_call_or_break_transport(self):
        calls = {"name": "gargli_submit", "arguments": {"unsettled": True}}
        error, ping = self.exchange(initialize(), rpc("notifications/initialized"),
                                    rpc("tools/call", calls, id=1), rpc("ping", id=2))[1:]
        self.assertEqual(error["error"]["code"], -32603)
        self.assertIn("gargli_status", error["error"]["message"])
        self.assertEqual(self.tools.calls, [("gargli_submit", {"unsettled": True})])
        self.assertEqual(ping["result"], {})

    def test_oversize_and_malformed_frames_are_rejected_without_side_effects(self):
        call = json.dumps(rpc("tools/call", {"name": "gargli_submit", "arguments": {}}, id=9)).encode()
        replies = self.exchange(initialize(), rpc("notifications/initialized"), b" " * (MAX_FRAME + 1) + call + b"\n",
                                b'{"x":1,"x":2}\n', b'{"a":NaN}\n', b'\xff\n', b'[]\n',
                                rpc("ping", id="alive"), call)
        self.assertEqual([r.get("error", {}).get("code") for r in replies[1:]],
                         [-32700, -32700, -32700, -32700, -32600, None, -32700])
        self.assertEqual(replies[-2]["id"], "alive")
        self.assertEqual(self.tools.calls, [])
