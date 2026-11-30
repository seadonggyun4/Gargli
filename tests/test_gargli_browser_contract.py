import copy
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from gargli import inputs
from gargli.mcp_tools import TOOLS, ToolSession


class BrowserContractTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "project"
        example = Path(__file__).resolve().parents[1] / "examples/login"
        shutil.copytree(example, self.root)
        self.config_path = self.root / "gargli.json"
        config = inputs.load(self.config_path)
        self.marker = self.root / "browser-was-launched"
        config["checkers"]["browser"] = {
            **config["checkers"]["login"], "format": "playwright-browser",
            "argv": ["python3", "-c", "from pathlib import Path; Path('browser-was-launched').touch()"],
        }
        self.config_path.write_text(json.dumps(config))
        self.session = ToolSession(self.config_path)
        self.contract = inputs.load(self.root / "checklist.json")
        self.view = {"target": "product/index.html", "screen": "cart", "state": "empty",
                     "viewport": {"width": 300, "height": 200}}

    def submit(self):
        registered = self.session.call("gargli_register", {"checklist": self.contract})
        return self.session.call("gargli_submit", {"contract": registered["contract"],
                                 "snapshot": registered["snapshot"], "request_id": "first"})

    def test_api_only_dispatches_just_api_with_browser_checker_available(self):
        run = self.submit()
        self.assertEqual(run["current_verdict"], "PASSED")
        self.assertEqual(list(run["result"]["receipts"]), ["login"])
        self.assertFalse(self.marker.exists())

    def test_no_browser_pass_from_an_unbound_report_or_implicit_browser_case(self):
        first, second = self.contract["items"]
        first["browser"] = self.view  # A generic checker cannot certify a rendered screen.
        second["checker"] = "browser"  # A series of assertions alone cannot bind a viewport.
        run = self.submit()
        self.assertEqual(run["current_verdict"], "UNVERIFIED")
        self.assertEqual([r["code"] for r in run["result"]["items"]], ["BROWSER_CONTRACT_MISMATCH"] * 2)
        self.assertEqual(run["calls"], 0)
        self.assertFalse(self.marker.exists())

    def test_screenshot_requirement_needs_a_registered_reference(self):
        self.contract["items"] = [dict(self.contract["items"][0], browser=self.view, checker="browser",
                                       evidence_requirements=["case_result", "screenshot"])]
        run = self.submit()
        self.assertEqual(run["result"]["items"][0]["code"], "UNSUPPORTED_EVIDENCE")
        self.assertFalse(self.marker.exists())

    def test_paths_are_bounded_by_the_operator_inventories(self):
        item = self.contract["items"][0]
        for bad in ({"target": "/index.html"}, {"target": "product/../index.html"},
                    {"target": "private/elsewhere.html"}, {"reference": "product/expected.png"},
                    {"reference": "private/untracked.png"}, {"reference": "checks/report.txt"},
                    {"reference": "checks/.golem/expected.png"}, {"target": "checks/source.html"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                item["browser"] = {**self.view, **bad}
                self.session.call("gargli_register", {"checklist": self.contract})
        self.assertFalse(self.marker.exists())

    def test_viewport_type_and_case_identity(self):
        item = self.contract["items"][0]
        for invalid in (True, 0, 4097, 3.5, "300"):
            item["browser"] = {**self.view, "viewport": {"width": invalid, "height": 100}}
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                inputs.checklist(self.contract)
        item["browser"] = self.view
        other = dict(copy.deepcopy(item), id="different")
        self.contract["items"].append(other)
        self.assertEqual(inputs.checklist(self.contract), self.contract)
        other["browser"]["state"] = "paid"
        with self.assertRaisesRegex(ValueError, "different browser observations"):
            inputs.checklist(self.contract)

    def test_discovery_preserves_p3_and_describes_optional_browser_fields(self):
        register, _, _ = TOOLS
        schema = register["inputSchema"]["properties"]["checklist"]["properties"]["items"]["items"]
        self.assertNotIn("browser", schema["required"])
        browser_schema = schema["properties"]["browser"]
        self.assertEqual(set(browser_schema["required"]), {"screen", "state", "target", "viewport"})
        self.assertIn("reference", browser_schema["properties"])
        self.assertEqual(browser_schema["properties"]["viewport"]["properties"]["width"]["maximum"],
                         inputs.MAX_VIEWPORT)

    def test_checker_receives_hashes_from_the_registered_inputs(self):
        doc = self.root / self.view["target"]
        doc.write_bytes(b"registered main document")
        view = {**self.view, "reference": "checks/not-yet-provided.png"}
        self.contract["items"] = [dict(self.contract["items"][0], browser=view, checker="browser")]
        with patch("gargli.service.run_checker", return_value={"cases": {}, "receipt": {"reason": "EXITED"}}) as spy:
            result = self.submit()
        self.assertEqual(result["current_verdict"], "UNVERIFIED")
        self.assertEqual(spy.call_args.kwargs["browser_hashes"],
                         {view["target"]: hashlib.sha256(doc.read_bytes()).hexdigest(), view["reference"]: None})

    def test_pre_p4_unknown_checker_contract_cannot_silently_gain_execution(self):
        from gargli.service import Service
        svc = Service(self.config_path, self.session.state)
        criteria = svc._criteria()
        del criteria["browser_adapter_version"]
        self.contract["items"][0]["checker"] = "browser"
        old = {"checklist": self.contract, "criteria": criteria}
        signature = inputs.digest(old)
        svc.history.register(svc.task, signature, old)
        result = svc.submit(signature, inputs.inventory(svc.root, svc.config["target"]), "old-grant")
        self.assertEqual((result["state"], result["stop_reason"]), ("NOT_RUN", "CHECKER_CHANGE_REVIEW_REQUIRED"))
        self.assertFalse(self.marker.exists())
