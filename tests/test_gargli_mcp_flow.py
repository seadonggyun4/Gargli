"""End-to-end stdio regression shared by Codex and Claude configurations."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from gargli.mcp_tools import ToolSession


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "login"


class ToolFlowTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "login"
        shutil.copytree(EXAMPLE, self.root)
        self.config = self.root / "gargli.json"
        self.checklist = json.loads((self.root / "checklist.json").read_text())
        self.state = self.root / ".gargli" / "history.db"

    def test_stdio_fail_fix_pass_and_readback_share_cli_history(self):
        product = self.root / "product" / "login.py"
        correct = product.read_text()
        bug = correct.replace('"401 Unauthorized", []', '"401 Unauthorized", [("Set-Cookie", "bad")]')
        self.assertNotEqual(bug, correct)
        product.write_text(bug)
        with subprocess.Popen([sys.executable, "-m", "gargli.mcp", "--config", str(self.config)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as server:
            self.addCleanup(server.kill)
            sequence = 0

            def rpc(method, params):
                nonlocal sequence
                sequence += 1
                msg = {"jsonrpc": "2.0", "id": sequence, "method": method, "params": params}
                server.stdin.write(json.dumps(msg) + "\n")
                server.stdin.flush()
                reply = json.loads(server.stdout.readline())
                self.assertEqual(reply["id"], sequence)
                return reply["result"]

            def call(name, **kwargs):
                reply = rpc("tools/call", {"name": "gargli_" + name, "arguments": kwargs})
                self.assertFalse(reply["isError"], reply)
                return reply["structuredContent"]

            try:
                rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                   "clientInfo": {"name": "regression", "version": "1"}})
                server.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
                names = [t["name"] for t in rpc("tools/list", {})["tools"]]
                self.assertCountEqual(names, ["gargli_register", "gargli_submit", "gargli_status"])
                self.assertFalse(self.state.exists())
                registered = call("register", checklist=self.checklist)
                contract, target = registered["contract"], registered["snapshot"]
                failed = call("submit", contract=contract, snapshot=target, request_id="first")
                self.assertEqual((failed["current_verdict"], failed["next_action"]), ("CHANGES_REQUIRED", "revise"))
                [failure] = [row for row in failed["result"]["feedback"] if row["code"] == "CASE_FAILED"]
                self.assertEqual(failure["item"], "AUTH-02")
                self.assertIn("present=True", failure["observed"])
                self.assertTrue(failure["evidence"])
                self.assertEqual(call("status", request_id="first")["run_id"], failed["run_id"])
                product.write_text(correct)
                self.assertEqual(call("status", run_id=failed["run_id"])["current_verdict"], "STALE")
                stale = call("submit", contract=contract, snapshot=target, request_id="outdated")
                self.assertEqual(stale["state"], "NOT_RUN")
                current = call("status")
                self.assertEqual(current["contract"], contract)
                self.assertNotEqual(current["snapshot"], target)
                passed = call("submit", contract=contract, snapshot=current["snapshot"], request_id="fixed")
                self.assertEqual((passed["current_verdict"], passed["next_action"]), ("PASSED", "report"))
                self.assertEqual(passed["attempt"], 2)
                self.assertEqual(call("status", run_id=passed["run_id"]), passed)
            finally:
                server.stdin.close()
                server.wait(timeout=10)
        cli = subprocess.check_output([sys.executable, "-m", "gargli", "--config", str(self.config),
                                       "status", "--request-id", "fixed"])
        self.assertEqual(json.loads(cli), passed)

    def test_model_cannot_change_runner_scope_or_contract(self):
        tools = ToolSession(self.config)
        for field in ("config", "state", "argv", "previous", "reason"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                tools.call("gargli_register", {"checklist": self.checklist, field: "ignored?"})
        with self.assertRaises(ValueError):
            tools.call("gargli_revise_contract", {})
        with self.assertRaises(ValueError):
            tools.call("gargli_status", {})
        self.assertFalse(self.state.exists())
        registered = tools.call("gargli_register", {"checklist": self.checklist})
        changed = dict(self.checklist, items=self.checklist["items"][:1])
        with self.assertRaisesRegex(ValueError, "CONTRACT_CHANGE_REVIEW_REQUIRED"):
            tools.call("gargli_register", {"checklist": changed})
        with self.assertRaises(ValueError):
            tools.call("gargli_status", {"run_id": "a", "request_id": "b"})
        for query in ({"preflight": False}, {"preflight": 1}, {"preflight": True, "run_id": "existing"},
                      {"preflight": True, "evidence_file": "another-project.json"}):
            with self.subTest(query=query), self.assertRaises(ValueError):
                tools.call("gargli_status", query)
        with self.assertRaises(ValueError):
            tools.call("gargli_submit", {"contract": "x", "snapshot": "y", "request_id": "bad"})
        args = {"contract": registered["contract"], "snapshot": registered["snapshot"], "request_id": "first"}
        checker = self.root / "checks" / "login_test.py"
        checker.write_text('raise RuntimeError("changed baseline must never execute")')
        blocked = tools.call("gargli_submit", args)
        self.assertEqual((blocked["state"], blocked["stop_reason"]), ("NOT_RUN", "CHECKER_CHANGE_REVIEW_REQUIRED"))
        self.config.write_text(self.config.read_text().replace("login-api", "different-task"))
        with self.assertRaisesRegex(ValueError, "configuration changed"):
            tools.call("gargli_register", {"checklist": self.checklist})


if __name__ == "__main__":
    unittest.main()
