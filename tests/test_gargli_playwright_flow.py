"""A real project assertion changes from red to green under an immutable checklist."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from gargli.service import Service


@unittest.skipUnless(os.environ.get("GARGLI_PLAYWRIGHT_CLI"), "select an installed Playwright Test CLI")
class PlaywrightFlowTests(unittest.TestCase):
    def test_fix_and_recheck_the_same_case(self):
        tool = Path(os.environ["GARGLI_PLAYWRIGHT_CLI"]).resolve(strict=True)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tests = root / "checks"
            tests.mkdir()
            target = root / "login.cjs"
            target.write_text("exports.login = () => ({status: 401, session: true});")
            api = json.dumps(str(tool.with_name("test.js")))
            (tests / "login.spec.js").write_text(
                f"const {{test, expect}} = require({api});\n"
                "const {login} = require('../login.cjs');\n"
                "test('reject invalid token', () => {\n"
                "  expect(login('bad')).toEqual({status:401, session:false});\n"
                "});\n"
            )
            config = root / "config.json"
            config.write_text(json.dumps({
                "root": ".", "task": "token", "target": ["login.cjs"], "baseline": ["checks"],
                "environment": "local-node", "checkers": {"api": {"format": "playwright-json",
                    "argv": ["node", str(tool), "test", "--retries=0", "--reporter=json", "--workers=1"],
                    "version": "fixture-1", "target_mode": "local-process"}}
            }))
            qa = Service(config, root / "history.db")
            registered = qa.register({"request": "Reject invalid login", "include": ["API"], "exclude": ["UI"],
                "items": [{"id": "auth", "basis": "login requirement", "expectation": "No session on rejection",
                           "checker": "api", "case": "reject invalid token", "evidence_requirements": ["case_result"]}]})
            contract = registered["contract"]
            bad = qa.submit(contract, qa.snapshot()["snapshot"], "broken")
            self.assertEqual(bad["current_verdict"], "CHANGES_REQUIRED", bad)
            self.assertEqual(bad["next_action"], "revise")
            self.assertEqual(bad["result"]["feedback"][0]["code"], "CASE_FAILED")
            target.write_text("exports.login = () => ({status: 401, session: false});")
            fixed = qa.submit(contract, qa.snapshot()["snapshot"], "fixed")
            self.assertEqual(fixed["current_verdict"], "PASSED", fixed)
            self.assertEqual(fixed["attempt"], 2)
            self.assertEqual(qa.status(bad["run_id"])["current_verdict"], "STALE")
