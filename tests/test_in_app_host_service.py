"""Signed fixture-host evidence through real MCP stdio and a disposable QA ledger.

No browser is launched. This verifies Gargli's consumer, not the availability of
capture or physical printing on a Codex client.
"""
from contextlib import closing
import copy
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from gargli import design_states
from gargli.design_scope import compile_scope
from gargli.history import History
import test_control_print_policy as print_fixture


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
TIMEOUT = 20


@unittest.skipUnless(shutil.which("ssh-keygen") and all(
    design_states._pdf_tool(tool) for tool in ("pdfinfo", "pdftotext", "pdftoppm")
), "requires OpenSSH and native Poppler")
class SignedHostServiceTests(unittest.TestCase):
    def setUp(self):
        scope = print_fixture.PrintPolicyScope()
        scope.setUp()
        self.addCleanup(scope.doCleanups)
        base = scope.fixture.fixture
        self.root = base.root.resolve()
        self.manifest = copy.deepcopy(base.manifest)
        # Only the closed state owns a print action. The second capture must be
        # independent even when its original PNG bytes are identical.
        self.manifest["requirements"][0]["states"][1]["kind"] = "screen"
        self.manifest["cases"][1].pop("actions")
        self.manifest["cases"][1]["max_changed_fraction"] = 0.1
        shutil.copyfile(self.root / "reference/form.html", self.root / "product/form.html")

        # The model-facing configuration and its staged inputs never contain the
        # test issuer's secret. The test subprocess stands in for the real host.
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.host = Path(temp.name).resolve()
        self.key = self.host / "test-only-key"
        subprocess.run([shutil.which("ssh-keygen"), "-q", "-t", "ed25519", "-N", "",
                        "-f", str(self.key)], check=True, timeout=10)
        pub = self.key.with_suffix(".pub").read_text().split()
        self.checker = self.root / "checks/synthetic_relay.py"
        self.checker.parent.mkdir()
        shutil.copyfile(FIXTURES / "in_app_host_relay.py", self.checker)
        shutil.copyfile(FIXTURES / "in_app_signed_fixture.py", self.host / "host.py")

        self.config = dict(base.config, task="synthetic-host-test", environment="local",
                           root=".", project_scope="ui", baseline=["reference", "checks"])
        self.config["design"] = dict(base.config["design"], in_app_host={"public_key": " ".join(pub[:2])})
        self.config["checkers"] = {"trusted-states": {
            "version": "1", "format": "cases-json", "target_mode": "local-process",
            "timeout_seconds": TIMEOUT, "argv": [sys.executable, "-I", "-B",
                                                "checks/synthetic_relay.py", str(ROOT),
                                                str(self.host / "host.py")]}}
        self.freeze()
        self.path = self.root / "gargli.json"
        self.path.write_text(json.dumps(self.config))
        self.state = self.root / ".gargli/history.db"

    def freeze(self):
        (self.root / "reference/views.json").write_text(json.dumps(self.manifest))
        frozen = compile_scope(self.root, self.config)
        plan = {key: frozen[key] for key in ("cases", "requirements")}
        plan["entries"] = {
            c[side]: hashlib.sha256((self.root / c[side]).read_bytes()).hexdigest()
            for c in plan["cases"] for side in ("reference", "target")
        }
        (self.host / "frozen-scope.json").write_text(json.dumps(plan))

    def call(self, name, arguments):
        # Start a fresh MCP connection for every read so agreement cannot come
        # from a Python fixture's cached result.
        packets = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                        "clientInfo": {"name": "synthetic-host-test", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": name, "arguments": arguments}},
        ]
        rpc = subprocess.run([sys.executable, "-B", "-m", "gargli.mcp", "--config", str(self.path)],
                             cwd=ROOT, input="".join(json.dumps(p) + "\n" for p in packets),
                             capture_output=True, text=True, timeout=45, check=True)
        _, response = [json.loads(line) for line in rpc.stdout.splitlines()]
        self.assertIn("result", response, response)
        result = response["result"]
        self.assertFalse(result["isError"], result)
        return result["structuredContent"]

    def submit(self, mode):
        # Test-only issuer setup. No model edits this file and it is outside the
        # QA inventory, project settings and signed verifier.
        (self.host / "scenario").write_text(mode)
        checklist = {"request": "Build the form.", "include": ["Business form"],
                     "exclude": [], "items": []}
        registered = self.call("gargli_register", {"checklist": checklist})
        self.assertEqual(registered["items"], 1)
        self.assertEqual(registered["design_scope"]["required_items"], ["M4-FORM"])
        status = self.call("gargli_status", {})
        args = {"contract": registered["contract"], "snapshot": status["snapshot"], "request_id": mode}
        before = History(self.state, readonly=True).time_budget(self.config["task"])
        run = self.call("gargli_submit", args)
        self.assertRegex(run.get("run_id", ""), "^[a-f0-9]{32}$", run)
        after = History(self.state, readonly=True).time_budget(self.config["task"])
        expected_seconds = TIMEOUT * len(self.manifest.get("state_batches", [None]))
        self.assertEqual(after["used_seconds"] - before["used_seconds"], expected_seconds)
        by_run = self.call("gargli_status", {"run_id": run["run_id"]})
        by_request = self.call("gargli_status", {"request_id": mode})
        self.assertEqual(by_run["result"], run["result"])
        self.assertEqual(by_request["run_id"], run["run_id"])
        self.assertEqual(len(run["result"]["items"]), 1)
        parent, = run["result"]["items"]
        self.assertEqual([s["case"] for s in parent["state_results"]], ["closed-case", "open-case"])
        return args, run, parent

    def bindings(self):
        return [json.loads(line) for line in (self.host / "calls").read_text().splitlines()]

    def test_signed_capture_and_key_bound_print_share_one_official_id_and_budget(self):
        args, run, parent = self.submit("valid")
        self.assertEqual((run["current_verdict"], parent["status"]), ("PASSED", "PASS"), parent)
        first, second = parent["state_results"]
        self.assertEqual(first["strict_pixels"], {"changed": 10, "compared": 100, "exact_match": False})
        self.assertEqual(first["threshold"]["maximum"], 0.1)
        self.assertEqual(first["reviewed_controls"][0]["status"], "PASS")
        self.assertEqual(second["strict_pixels"]["changed"], 0)
        receipts = [s["in_app_host"] for s in (first, second)]
        self.assertEqual(receipts[0]["authority_sha256"], receipts[1]["authority_sha256"])
        self.assertEqual(len({d for r in receipts for d in r["statements_sha256"].values()}), 4)
        self.assertEqual([b["case_id"] for b in self.bindings()], ["closed-case", "open-case"])
        budget = History(self.state, readonly=True).time_budget(self.config["task"])
        calls = (self.host / "calls").read_bytes()
        again = self.call("gargli_submit", args)
        self.assertEqual(again["run_id"], run["run_id"])
        self.assertEqual(again["result"], run["result"])
        self.assertEqual((self.host / "calls").read_bytes(), calls)
        self.assertEqual(History(self.state, readonly=True).time_budget(self.config["task"]), budget)
        with closing(sqlite3.connect(self.state)) as db:
            for table in ("requests", "runs"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 1)

    def test_one_different_pdf_pixel_at_screen_boundary_is_a_product_difference(self):
        _, run, parent = self.submit("pdf-pixel")
        self.assertEqual((run["current_verdict"], parent["status"]), ("CHANGES_REQUIRED", "FAIL"), parent)
        first, second = parent["state_results"]
        self.assertEqual((first["changed_pixels"], second["status"]), (10, "PASS"))
        self.assertIn("print_pixels_or_geometry", first["reviewed_controls"][0]["differences"]["target"])

    def test_authentic_pdf_for_different_recipient_or_in_wrong_order_fails(self):
        for mode in ("wrong-recipient", "wrong-order"):
            with self.subTest(mode=mode):
                self.config["task"] = "test-" + mode
                self.path.write_text(json.dumps(self.config))
                if mode == "wrong-order":
                    for side in ("reference", "target"):
                        self.manifest["control_contracts"][0][side]["outcome"]["expected_ids"] = ["SYN-A", "SYN-B"]
                    self.freeze()
                _, run, parent = self.submit(mode)
                first, second = parent["state_results"]
                self.assertEqual((run["current_verdict"], second["status"]), ("CHANGES_REQUIRED", "PASS"), parent)
                self.assertIn("print_record_order", first["reviewed_controls"][0]["differences"]["target"])

    def test_screen_above_its_own_limit_fails_despite_identical_pdf(self):
        _, run, parent = self.submit("screen-pixel")
        self.assertEqual((run["current_verdict"], parent["status"]), ("CHANGES_REQUIRED", "FAIL"), parent)
        first, _ = parent["state_results"]
        self.assertEqual(first["changed_pixels"], 11)
        self.assertEqual(first["reviewed_controls"][0]["status"], "PASS")

    def test_tampered_bytes_signed_wrong_scope_canceled_job_and_absent_authority_cannot_grade(self):
        for mode in ("tampered", "wrong-snapshot", "canceled", "wrong-tab", "unsigned"):
            with self.subTest(mode=mode):
                self.config["task"] = "test-" + mode
                self.path.write_text(json.dumps(self.config))
                _, run, parent = self.submit(mode)
                first, second = parent["state_results"]
                self.assertEqual((run["current_verdict"], first["status"], second["status"]),
                                 ("UNVERIFIED", "UNVERIFIED", "PASS"), parent)
                self.assertEqual(first["code"], "HOST_PROOF_UNAVAILABLE" if mode == "unsigned" else "HOST_PROOF_INVALID")

    def test_replayed_capture_event_cannot_satisfy_two_required_states(self):
        _, run, parent = self.submit("replay")
        self.assertEqual((run["current_verdict"], parent["status"]), ("UNVERIFIED", "UNVERIFIED"), parent)
        self.assertEqual([s["status"] for s in parent["state_results"]], ["UNVERIFIED", "UNVERIFIED"], parent)

    def test_separate_batches_share_one_reservation_and_reject_reused_events_across_challenges(self):
        self.manifest["state_batches"] = [
            {"id": "first", "cases": ["closed-case"], "timeout_seconds": TIMEOUT},
            {"id": "second", "cases": ["open-case"], "timeout_seconds": TIMEOUT}]
        self.freeze()
        for mode in ("batch-valid", "batch-replay"):
            with self.subTest(mode=mode):
                self.config["task"] = "test-" + mode
                self.path.write_text(json.dumps(self.config))
                _, run, parent = self.submit(mode)
                receipt = run["result"]["receipts"]["trusted-states"]
                self.assertEqual(receipt["run_id"], run["run_id"])
                self.assertEqual([b["batch_id"] for b in receipt["batches"]], ["first", "second"])
                calls = [b for b in self.bindings() if b["host_challenge"]["request_id"] == mode]
                self.assertEqual([b["batch"]["batch_id"] for b in calls], ["first", "second"])
                self.assertEqual({b["host_challenge"]["run_id"] for b in calls}, {run["run_id"]})
                self.assertEqual({b["batch"]["run_id"] for b in calls}, {run["run_id"]})
                self.assertEqual(len({b["nonce"] for b in calls}), 2)
                if mode == "batch-replay":
                    self.assertEqual(run["current_verdict"], "UNVERIFIED", parent)
                    self.assertEqual([s["code"] for s in parent["state_results"]], ["STATE_RESPONSE_REPLAY"] * 2)
                else:
                    self.assertEqual(run["current_verdict"], "PASSED", parent)
                    self.assertEqual([s["status"] for s in parent["state_results"]], ["PASS", "PASS"])
