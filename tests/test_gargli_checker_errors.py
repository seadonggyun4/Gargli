"""Separate observed checker faults from independently verified product outcomes."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gargli import inputs
from gargli.__main__ import main
from gargli.adapters import run_checker
from gargli.codex_hook import stop_response
from gargli.history import HistoryError
from gargli.mcp_tools import ToolSession


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "login"
FAULT = {"id": "valid", "status": "UNVERIFIED", "code": "CHECKER_ERROR",
         "observed": "Checker fixture referenced the wrong accessible name."}
PRODUCT_FAIL = {"id": "invalid", "status": "FAIL", "observed": "Product returned HTTP 200 instead of 401."}
GOOD = {"id": "valid", "status": "PASS", "observed": "Session created."}


class CheckerFaultTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "project"
        shutil.copytree(EXAMPLE, self.root)
        self.config = self.root / "gargli.json"
        self.runner = self.root / "checks/login_test.py"
        self.suite = self.root / "product/report.json"
        self.runner.write_text("from pathlib import Path\nprint(Path('product/report.json').read_text())\n")
        self.checklist = inputs.load(self.root / "checklist.json")
        self.session = ToolSession(self.config)

    def register(self):
        return self.session.call("gargli_register", {"checklist": self.checklist})["contract"]

    def submit(self, request, rows):
        self.suite.write_text(json.dumps({"cases": rows}))
        snapshot = self.session.call("gargli_status", {})
        return self.session.call("gargli_submit", {
            "contract": snapshot["contract"], "snapshot": snapshot["snapshot"], "request_id": request})

    def review(self, previous):
        with redirect_stdout(io.StringIO()) as output:
            code = main(["--config", str(self.config), "revise", str(self.root / "checklist.json"),
                         "--previous", previous, "--reason", "Reviewed the checker fixture correction"])
        return code, json.loads(output.getvalue())

    def test_fault_preserves_history_and_stops_until_exact_checker_review(self):
        initial = self.register()
        first = self.submit("one", [GOOD, PRODUCT_FAIL])
        self.assertEqual(first["next_action"], "revise")
        mixed = self.submit("two", [FAULT, PRODUCT_FAIL])
        self.assertEqual((mixed["current_verdict"], mixed["stop_reason"], mixed["next_action"]),
                         ("BLOCKED", "CHECKER_REVIEW_REQUIRED", "stop"))
        result, guide = mixed["result"], mixed["repair_guidance"]
        self.assertEqual([r["status"] for r in result["items"]], ["UNVERIFIED", "FAIL"])
        self.assertEqual(guide["product_failures"], ["AUTH-02"])
        self.assertEqual(guide["checker_errors"][0]["observed"], FAULT["observed"])
        self.assertEqual(guide["checker_errors"][0]["evidence"], result["items"][0]["evidence"])
        self.assertEqual(result["progress"]["best_run_id"], first["run_id"])
        self.assertEqual(result["progress"]["stagnant_attempts"], first["result"]["progress"]["stagnant_attempts"])
        self.assertEqual(guide["regressed_items"], [])
        self.assertNotIn("checkpoint", result)
        receipt = result["receipts"]["login"]
        self.assertRegex(receipt["checker_input_digest"], r"^[a-f0-9]{64}$")
        self.assertEqual(result["items"][1]["evidence"], "stdout:sha256:" + receipt["stdout_sha256"])

        with patch("gargli.service.run_checker", side_effect=AssertionError("unexpected resubmission")):
            self.assertEqual(self.register(), initial)
            self.assertEqual(self.session.call("gargli_status", {})["lineage_stop_reason"], mixed["stop_reason"])
            with self.assertRaisesRegex(HistoryError, "CHECKER_REVIEW_REQUIRED"):
                self.submit("changed-product", [GOOD, dict(PRODUCT_FAIL, status="PASS")])
            event = {"hook_event_name": "Stop", "cwd": str(self.root), "session_id": "test"}
            self.assertIn("CHECKER_REVIEW_REQUIRED", stop_response(event, self.config, initial)["systemMessage"])
            self.assertNotIn("decision", stop_response(event, self.config, initial))
            (self.root / "checks/unrelated.txt").write_text("Not an input to login_test.py")
            self.assertEqual(self.review(initial)[1]["error"], "CHECKER_REVIEW_REQUIRED")
            self.runner.write_text(self.runner.read_text().replace("print(", "# Reviewed checker change\nprint("))
            with self.assertRaisesRegex(HistoryError, "CONTRACT_CHANGE_REVIEW_REQUIRED"):
                self.register()
            status, revision = self.review(initial)
            self.assertEqual(status, 0, revision)
            self.assertNotEqual(initial, revision["contract"])
        fixed = self.submit("fixed", [GOOD, dict(PRODUCT_FAIL, status="PASS", observed="HTTP 401.")])
        self.assertEqual((fixed["current_verdict"], fixed["next_action"]), ("PASSED", "report"))
        old = self.session.call("gargli_status", {"run_id": mixed["run_id"]})
        self.assertEqual(old["current_verdict"], "STALE")
        self.assertEqual(old["result"], result)

    def test_contradictory_or_incomplete_marker_cannot_pass(self):
        self.checklist["items"] = self.checklist["items"][:1]
        self.register()
        for row in [dict(FAULT, status="PASS"), dict(FAULT, status="FAIL"), dict(FAULT, observed="")]:
            with self.subTest(row=row):
                self.suite.write_text(json.dumps({"cases": [row]}))
                spec = inputs.load(self.config)["checkers"]["login"]
                case = run_checker(spec, ["valid"], self.root)["cases"]["valid"]
                self.assertEqual((case["status"], case["code"]), ("UNVERIFIED", "INVALID_CHECKER_ERROR"))
        mixed = self.submit("ambiguous", [FAULT, GOOD])
        self.assertEqual(mixed["result"]["items"][0]["code"], "INVALID_CHECKER_ERROR")
        self.assertEqual(mixed["stop_reason"], "CHECKER_REVIEW_REQUIRED")

    def test_failure_message_and_an_unrequested_checker_error_do_not_change_product_verdict(self):
        self.register()
        actual = self.submit("product", [GOOD, dict(PRODUCT_FAIL, observed="CHECKER_ERROR text from user page"),
                                         dict(FAULT, id="outside-checklist")])
        self.assertEqual((actual["current_verdict"], actual["next_action"]), ("CHANGES_REQUIRED", "revise"))
        self.assertNotIn("checker_input_digest", actual["result"]["receipts"]["login"])

    def test_invalid_report_requires_operator_review(self):
        self.runner.write_text("print('not a case report')\n")
        self.register()
        result = self.submit("malformed", [])
        self.assertEqual((result["result"]["receipts"]["login"]["reason"], result["stop_reason"]),
                         ("INVALID_REPORT", "CHECKER_REVIEW_REQUIRED"))

    def test_fault_and_uncertain_second_checker_never_retry(self):
        config = inputs.load(self.config)
        config["checkers"]["second"] = config["checkers"]["login"]
        self.config.write_text(json.dumps(config))
        self.checklist["items"][1]["checker"] = "second"
        self.session = ToolSession(self.config)
        self.register()
        def observe(spec, cases, *args, **kwargs):
            if cases == ["valid"]:
                return run_checker(spec, cases, *args, **kwargs)
            return {"cases": {}, "receipt": {"reason": "OUTCOME_UNKNOWN"}}
        with patch("gargli.service.run_checker", side_effect=observe):
            mixed = self.submit("uncertain", [FAULT, PRODUCT_FAIL])
        self.assertEqual((mixed["state"], mixed["stop_reason"], mixed["next_action"]),
                         ("OUTCOME_UNKNOWN", "OUTCOME_UNKNOWN", "stop"))
        self.assertIn("checker_input_digest", mixed["result"]["receipts"]["login"])
        self.assertNotIn("checker_input_digest", mixed["result"]["receipts"]["second"])

    def test_repair_only_the_declared_transitive_checker_script(self):
        config = inputs.load(self.config)
        helper = self.root / "checks/behavior.py"
        helper.write_text(f"print({json.dumps({'cases': [FAULT, PRODUCT_FAIL]})!r})\n")
        self.runner.write_text("import runpy\nrunpy.run_path('checks/behavior.py')\n")
        config["checkers"]["login"]["review_files"] = ["checks/behavior.py"]
        self.config.write_text(json.dumps(config))
        self.session = ToolSession(self.config)
        initial = self.register()
        mixed = self.submit("broken-helper", [])
        self.assertEqual(mixed["stop_reason"], "CHECKER_REVIEW_REQUIRED")
        self.assertEqual(mixed["result"]["receipts"]["login"]["checker_review_files"], ["checks/behavior.py"])
        (self.root / "checks/other.py").write_text("# unrelated\n")
        self.assertEqual(self.review(initial)[1]["error"], "CHECKER_REVIEW_REQUIRED")
        config["checkers"]["login"]["review_files"].append("checks/other.py")
        self.config.write_text(json.dumps(config))
        self.assertEqual(self.review(initial)[1]["error"], "CHECKER_REVIEW_REQUIRED")
        config["checkers"]["login"]["review_files"].pop()
        self.config.write_text(json.dumps(config))
        case = dict(FAULT, status="FAIL", observed="Login response missing its new session.")
        del case["code"]
        helper.write_text(f"print({json.dumps({'cases': [case, PRODUCT_FAIL]})!r})\n")
        self.assertEqual(self.review(initial)[0], 0)
        ordinary = self.submit("repaired-helper", [])
        self.assertEqual(ordinary["current_verdict"], "CHANGES_REQUIRED")
        self.assertEqual(ordinary["next_action"], "revise")
        self.assertNotIn("checker_input_digest", ordinary["result"]["receipts"]["login"])

    def test_review_files_require_declared_regular_unlinked_baseline_inputs(self):
        config = inputs.load(self.config)
        (self.root / "checks/link.py").symlink_to(self.root / "product/login.py")
        for file in ["product/login.py", "../outside.py", "/tmp/check.py", "checks/missing.py",
                     "checks/../product/login.py", "./checks/login_test.py", "checks/link.py", "checks"]:
            with self.subTest(file=file):
                config["checkers"]["login"]["review_files"] = [file]
                self.config.write_text(json.dumps(config))
                with self.assertRaisesRegex(ValueError, "review_files"):
                    ToolSession(self.config).call("gargli_register", {"checklist": self.checklist})

    def test_each_implicated_checker_must_be_reviewed(self):
        config = inputs.load(self.config)
        second = self.root / "checks/second.py"
        second.write_text(self.runner.read_text())
        config["checkers"]["second"] = dict(config["checkers"]["login"],
                                            argv=["python3", "-I", "-B", "checks/second.py"])
        self.config.write_text(json.dumps(config))
        self.checklist["items"][1]["checker"] = "second"
        (self.root / "checklist.json").write_text(json.dumps(self.checklist))
        self.session = ToolSession(self.config)
        initial = self.register()
        mixed = self.submit("two-faults", [FAULT, dict(FAULT, id="invalid")])
        self.assertEqual({e["checker"] for e in mixed["repair_guidance"]["checker_errors"]}, {"login", "second"})
        self.runner.write_text(self.runner.read_text() + "# first checker repaired\n")
        self.assertEqual(self.review(initial)[1]["error"], "CHECKER_REVIEW_REQUIRED")
        second.write_text(second.read_text() + "# second checker repaired\n")
        self.assertEqual(self.review(initial)[0], 0)

    def test_contract_revision_during_faulty_run_does_not_release_stop(self):
        initial = self.register()
        def revise_during_checker(spec, cases, *args, **kwargs):
            report = run_checker(spec, cases, *args, **kwargs)
            self.runner.write_text(self.runner.read_text() + "# checker correction\n")
            self.assertEqual(self.review(initial)[0], 0)
            return report
        with patch("gargli.service.run_checker", side_effect=revise_during_checker):
            old = self.submit("during-revision", [FAULT, PRODUCT_FAIL])
        self.assertEqual(old["current_verdict"], "STALE")
        self.assertIn("checker_input_digest", old["result"]["receipts"]["login"])
        active = self.session.call("gargli_status", {})
        self.assertNotEqual(active["contract"], initial)
        self.assertEqual(active["lineage_stop_reason"], "CHECKER_REVIEW_REQUIRED")
        self.assertEqual(self.review(active["contract"])[0], 0)
        self.assertIsNone(self.session.call("gargli_status", {})["lineage_stop_reason"])
