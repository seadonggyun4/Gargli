"""A real Chromium page, frozen reference and product repair through the P3 tools."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

from gargli.mcp_tools import ToolSession


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "browser"


@unittest.skipUnless(os.environ.get("GARGLI_PLAYWRIGHT_CLI"), "select an installed Playwright Test CLI and Chromium")
class BrowserFlowTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "signal"
        generated = shutil.ignore_patterns("node_modules", ".gargli", "test-results", "online.png")
        shutil.copytree(EXAMPLE, self.root, ignore=generated)
        tool = Path(os.environ["GARGLI_PLAYWRIGHT_CLI"]).resolve(strict=True)
        modules = self.root / "node_modules"
        modules.mkdir()
        (modules / "playwright").symlink_to(tool.parent, target_is_directory=True)
        config_path = self.root / "gargli.json"
        config = json.loads(config_path.read_text())
        for checker in config["checkers"].values():
            checker["argv"][:1] = ["node", str(tool)]
        config_path.write_text(json.dumps(config))
        browser = os.environ.get("GARGLI_CHROMIUM_EXECUTABLE")
        self.render = ["node", "checks/render-reference.cjs"]
        if browser:
            executable = str(Path(browser).resolve(strict=True))
            self.render.append(executable)
            with (self.root / "playwright.config.cjs").open("a") as file:
                file.write("\nmodule.exports.use.launchOptions = "
                           + json.dumps({"executablePath": executable}) + ";\n")
        self.session = ToolSession(config_path)
        self.checklist = json.loads((self.root / "checklist.json").read_text())
        self.product = self.root / "product/indicator.html"

    def call(self, operation, **args):
        return self.session.call("gargli_" + operation, args)

    def test_observe_failures_then_repair_and_recheck_without_changing_reference(self):
        # Establish the independent design before registration. No submission
        # renders a new reference or repairs it.
        subprocess.run(self.render, cwd=self.root, check=True, timeout=30)
        reference = self.root / "checks/online.png"
        design = reference.read_bytes()
        original = self.product.read_text()
        self.product.write_text(original.replace('aria-label="Online"', 'aria-label="Offline"')
                               .replace("#00775c", "#ad3842"))
        registration = self.call("register", checklist=self.checklist)
        contract = registration["contract"]
        first = self.call("submit", contract=contract, snapshot=registration["snapshot"], request_id="broken")
        self.assertEqual((first["current_verdict"], first["next_action"]), ("CHANGES_REQUIRED", "revise"), first)
        first_rows = {row["id"]: row for row in first["result"]["items"]}
        self.assertEqual(first_rows["IDLE"]["status"], "PASS")
        self.assertEqual(first_rows["ONLINE"]["code"], "CASE_FAILED")
        self.assertEqual(first_rows["COLOR"]["code"], "VISUAL_MISMATCH")
        color = first_rows["COLOR"]["browser_evidence"]
        self.assertNotEqual(color["screenshot_sha256"], color["reference_sha256"])
        mismatch = first_rows["COLOR"]["progress_metrics"]["pixel_difference_fraction"]
        self.assertGreater(mismatch["value"], 0)
        self.assertLessEqual(mismatch["value"], 1)
        self.assertEqual(mismatch["direction"], "minimize")
        self.assertTrue(all(row["evidence"] for row in first["result"]["feedback"]))
        # A partial CSS repair still fails both checks. Only the measured area changes.
        partial = original.replace('aria-label="Online"', 'aria-label="Offline"').replace(
            "background: #00775c", "background: linear-gradient(to right, #ad3842 50%, #00775c 50%)")
        self.product.write_text(partial)
        midway = self.call("submit", contract=contract, snapshot=self.call("status")["snapshot"],
                           request_id="half-fixed")
        self.assertEqual(midway["next_action"], "revise", midway)
        self.assertEqual(midway["result"]["remaining_items"], first["result"]["remaining_items"])
        self.assertEqual(midway["result"]["progress"]["state"], "improved")
        half = next(row for row in midway["result"]["items"] if row["id"] == "COLOR")
        self.assertAlmostEqual(half["progress_metrics"]["pixel_difference_fraction"]["value"], 0.5)
        self.product.write_text(original)
        current = self.call("status")
        self.assertEqual(current["contract"], contract)
        self.assertNotEqual(current["snapshot"], registration["snapshot"])
        self.assertEqual(self.call("status", run_id=first["run_id"])["current_verdict"], "STALE")
        last = self.call("submit", contract=contract, snapshot=current["snapshot"], request_id="fixed")
        self.assertEqual((last["current_verdict"], last["next_action"]), ("PASSED", "report"), last)
        final_color = next(row for row in last["result"]["items"] if row["id"] == "COLOR")
        self.assertEqual(final_color["progress_metrics"]["pixel_difference_fraction"]["value"], 0)
        self.assertEqual(self.call("status", run_id=last["run_id"]), last)
        self.assertEqual(reference.read_bytes(), design)
        reference.write_bytes(b"modified baseline")
        held = self.call("submit", contract=contract, snapshot=current["snapshot"], request_id="unreviewed")
        self.assertEqual((held["state"], held["stop_reason"]), ("NOT_RUN", "CHECKER_CHANGE_REVIEW_REQUIRED"))

    def test_behavior_only_runs_only_selected_state_without_visual_reference(self):
        self.assertFalse((self.root / "checks/online.png").exists())
        self.checklist["items"] = self.checklist["items"][:1]
        registered = self.call("register", checklist=self.checklist)
        result = self.call("submit", contract=registered["contract"], snapshot=registered["snapshot"],
                           request_id="idle-only")
        self.assertEqual(result["current_verdict"], "PASSED", result)
        self.assertEqual(set(result["result"]["receipts"]), {"idle"})
