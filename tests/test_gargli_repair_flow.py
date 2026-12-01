"""Run the same fifteen registered cases through repairs, regression and recovery."""
import json
import shutil
import subprocess
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gargli import inputs
from gargli.progress import repair_policy
from gargli.codex_hook import stop_response
from gargli.mcp_tools import ToolSession
from gargli.service import Service


class RepairFlowTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "project"
        self.root.mkdir()
        self.file = self.root / "layout.json"
        self.config = self.root / "gargli.json"
        self.db = self.root / ".gargli/history.db"
        checker = self.root / "inspect.py"
        checker.write_text(
            "import json\nfrom pathlib import Path\n"
            "distances = json.loads(Path('layout.json').read_text())\n"
            "print(json.dumps({'cases': [{'id': str(i), 'status': 'PASS' if d == 0 else 'FAIL', "
            "'observed': f'{d} units from reference', 'metrics': {'distance': d}} "
            "for i, d in enumerate(distances)]}))\n"
        )
        self.config.write_text(json.dumps({
            "task": "layout", "environment": "local", "root": ".", "baseline": ["inspect.py"],
            "target": ["layout.json"], "checkers": {"layout": {"argv": [sys.executable, "-B", "inspect.py"],
            "target_mode": "local-process", "version": "1", "format": "cases-json",
            "progress_metrics": {"distance": {"direction": "minimize", "min_delta": 0.1}}}}}))
        self.set_distances(5.747)
        self.checklist = {"include": ["layout"], "exclude": [], "request": "Match all fifteen distances",
                          "items": [{"id": str(i), "checker": "layout", "case": str(i), "expectation": "distance zero",
                                     "basis": "reference", "evidence_requirements": ["case_result"]} for i in range(15)]}
        self.mcp = ToolSession(self.config)

    def set_distances(self, last, *, first=0):
        self.file.write_text(json.dumps([first] + [0] * 13 + [last]))

    def submit(self, request):
        snap = self.mcp.call("gargli_status", {})
        return self.mcp.call("gargli_submit", {"contract": snap["contract"], "snapshot": snap["snapshot"],
                                              "request_id": request})

    def test_14_of_15_through_five_repairs_to_current_full_pass(self):
        self.mcp.call("gargli_register", {"checklist": self.checklist})
        compared_to = None
        for i, distance in enumerate((5.747, 2.891, 2, 1, 0.3, 0)):
            self.set_distances(distance)
            run = self.submit(str(i))
            summary = run["result"]["progress"]
            self.assertEqual(summary["compared_to_run_id"], compared_to)
            self.assertEqual((summary["passed"], summary["total"]), (14 if distance else 15, 15))
            compared_to = run["run_id"]
            self.assertEqual(len(run["result"]["items"]), 15)
            if distance:
                self.assertEqual(run["next_action"], "revise")
                self.assertEqual(run["result"]["remaining_items"], ["14"])
                self.assertEqual(run["result"]["feedback"][0]["progress_metrics"]["distance"]["value"], distance)
            else:
                self.assertEqual((run["next_action"], run["current_verdict"]), ("report", "PASSED"))
            self.assertEqual(run["result"]["progress"]["best_run_id"], run["run_id"])

    def test_regression_reports_and_recovers_best_without_overwriting_current_product(self):
        self.mcp.call("gargli_register", {"checklist": self.checklist})
        self.submit("initial")
        self.set_distances(2)
        best = self.submit("best")
        expected_bytes = self.file.read_bytes()
        self.set_distances(1, first=1)
        mixed = self.submit("tradeoff")
        self.assertEqual(mixed["result"]["progress"]["state"], "mixed")
        self.set_distances(2.05, first=2)
        stopped = self.submit("regression")
        self.assertEqual(stopped["stop_reason"], "NO_PROGRESS")
        destination = self.root.parent / "recovered"
        svc = Service(self.config, self.db, readonly=True)
        with self.assertRaisesRegex(ValueError, "outside the project"):
            svc.recover_best(stopped["run_id"], self.root / "new")
        saved = svc.recover_best(stopped["run_id"], destination)
        self.assertEqual(saved["run_id"], best["run_id"])
        self.assertEqual((destination / self.file.name).read_bytes(), expected_bytes)
        self.assertNotEqual(self.file.read_bytes(), expected_bytes)
        with self.assertRaises(FileExistsError):
            svc.recover_best(stopped["run_id"], destination)
        (svc.store / saved["snapshot"] / self.file.name).write_text("corrupt")
        with self.assertRaisesRegex(ValueError, "does not match"):
            svc.recover_best(stopped["run_id"], self.root.parent / "another")

    def test_reverted_product_returns_original_receipt_and_newer_best_without_another_execution(self):
        self.mcp.call("gargli_register", {"checklist": self.checklist})
        first = self.submit("initial")
        self.set_distances(2)
        best = self.submit("better")
        self.set_distances(5.747)
        with patch("gargli.service.run_checker", side_effect=AssertionError("duplicate dispatch")):
            duplicate = self.submit("restored-older")
        self.assertEqual(duplicate["stop_reason"], "PREVIOUS_SNAPSHOT")
        self.assertEqual(duplicate["next_action"], "stop")
        self.assertEqual(duplicate["run_id"], first["run_id"])
        self.assertEqual(duplicate["result"], first["result"])
        self.assertEqual(duplicate["best_run_id"], best["run_id"])
        self.assertEqual(duplicate["latest_run_id"], best["run_id"])

    def test_v2_mixed_coverage_checkpoint_is_recoverable_alongside_strict_best(self):
        svc = Service(self.config, self.db)
        frozen = {"checklist": inputs.checklist(self.checklist), "criteria": svc._criteria(),
                  "repair_policy": repair_policy(svc.config.get("repair"), version=2)}
        svc.history.register(svc.task, inputs.digest(frozen), frozen)
        self.set_distances(1, first=1)
        strict_bytes = self.file.read_bytes()
        first = self.submit("baseline")
        self.set_distances(1.01, first=1)
        self.submit("flat")
        self.set_distances(2)
        coverage_bytes = self.file.read_bytes()
        gained = self.submit("gained")
        progress = gained["result"]["progress"]
        self.assertTrue(progress["targeted_continuation"])
        self.assertEqual(gained["next_action"], "revise")
        self.assertEqual(progress["best_run_id"], first["run_id"])
        self.assertEqual(progress["coverage_candidate"]["run_id"], gained["run_id"])
        self.set_distances(2.1)
        product = self.file.read_bytes()
        exhausted = self.submit("used")
        self.assertEqual((exhausted["next_action"], exhausted["stop_reason"]), ("stop", "NO_PROGRESS"))
        self.assertEqual(exhausted["result"]["progress"]["coverage_candidate"], progress["coverage_candidate"])
        svc = Service(self.config, self.db, readonly=True)
        for selector, expected, data in (("best", first, strict_bytes), ("coverage", gained, coverage_bytes)):
            with self.subTest(selector=selector):
                dest = self.root.parent / selector
                recovered = svc.recover_best(exhausted["run_id"], dest, candidate=selector)
                self.assertEqual((recovered["run_id"], recovered["snapshot"]),
                                 (expected["run_id"], expected["input_digest"]))
                self.assertEqual((dest / self.file.name).read_bytes(), data)
        self.assertEqual(self.file.read_bytes(), product)

    def test_operator_resumes_copy_then_hook_requires_repair_before_first_successor_run(self):
        svc = Service(self.config, self.db)
        frozen = {"checklist": inputs.checklist(self.checklist), "criteria": svc._criteria(),
                  "repair_policy": repair_policy(version=2)}
        old = inputs.digest(frozen)
        svc.history.register(svc.task, old, frozen)
        for i, (flow, desktop, mobile) in enumerate(((1, 2, 1.5), (1, 2, 1.7),
                                                    (0, 1.8, 1.7), (0, 1.55, 1.7))):
            self.file.write_text(json.dumps([flow, desktop, mobile] + [0] * 12))
            last = self.submit(f"source-{i}")
        self.assertEqual(last["stop_reason"], "NO_PROGRESS")
        source_bytes = self.db.read_bytes()
        copy = self.root.parent / "continuation"
        shutil.copytree(self.root, copy)
        config, db = copy / self.config.name, copy / ".gargli/history.db"
        command = [sys.executable, "-B", "-m", "gargli", "--config", str(config), "resume-progress",
                   "--contract", old, "--run-id", last["run_id"], "--snapshot", last["input_digest"],
                   "--reason", "Review measured progress on the same inputs", "--source-config", str(self.config)]
        def cli(*args):
            completed = subprocess.run([*command, *args], capture_output=True, text=True, timeout=20)
            return json.loads(completed.stdout)
        preview = cli()
        self.assertEqual(preview["state"], "ELIGIBLE")
        successor = preview["contract"]
        self.assertEqual(cli("--apply", "f"*64)["error"], "PROGRESS_RESUME_DIGEST_MISMATCH")
        self.assertEqual(db.read_bytes(), source_bytes)

        original_config = config.read_text()
        changed = json.loads(original_config)
        changed["checkers"]["layout"]["progress_metrics"]["distance"]["min_delta"] = 0.2
        config.write_text(json.dumps(changed))
        self.assertEqual(cli("--apply", successor)["error"], "PROGRESS_CRITERIA_CHANGED")
        config.write_text(original_config)
        self.assertEqual(cli("--apply", successor)["state"], "APPLIED")
        mcp = ToolSession(config)
        snap = mcp.call("gargli_status", {})
        self.assertEqual(snap["repair_resume"]["next_action"], "revise")
        self.assertEqual(snap["repair_guidance"]["continuation_basis"], "metric_gain")
        self.assertEqual(len(snap["repair_guidance"]["protect_items"]), 13)
        event = {"hook_event_name": "Stop", "cwd": str(copy.resolve()), "session_id": "resume-test"}
        self.assertIn("repair the product", stop_response(event, config.resolve(), successor)["reason"])
        self.assertNotIn("decision", stop_response(event, config.resolve(), successor))
        historical = mcp.call("gargli_status", {"run_id": last["run_id"]})
        self.assertEqual(historical["result"], last["result"])
        self.assertEqual(historical["current_verdict"], "STALE")
        (copy / self.file.name).write_text(json.dumps([0] * 15))
        ready = mcp.call("gargli_status", {})
        self.assertEqual(ready["repair_resume"]["next_action"], "submit")
        passed = mcp.call("gargli_submit", {"contract": successor, "snapshot": ready["snapshot"],
                                            "request_id": "changed-product"})
        self.assertEqual((passed["attempt"], passed["current_verdict"]), (5, "PASSED"))
        self.assertNotIn("repair_resume", mcp.call("gargli_status", {}))
        self.assertEqual(self.db.read_bytes(), source_bytes)

    def test_interrupted_reservation_can_recover_prior_bytes_without_settling_the_request(self):
        registered = self.mcp.call("gargli_register", {"checklist": self.checklist})
        best = self.submit("initial")
        initial = self.file.read_bytes()
        self.set_distances(1)
        svc = Service(self.config, self.db)
        _, pending = svc.history.begin(svc.task, registered["contract"], "crashed", svc.snapshot()["snapshot"])
        dest = self.root.parent / "saved"
        record = svc.recover_best(pending["run_id"], dest)
        self.assertEqual((record["run_id"], (dest / self.file.name).read_bytes()), (best["run_id"], initial))
        self.assertEqual(svc.status(pending["run_id"])["state"], "OUTCOME_UNKNOWN")

    def test_checkpoint_error_stops_but_preserves_checker_results_and_original_request(self):
        self.mcp.call("gargli_register", {"checklist": self.checklist})
        self.set_distances(0)
        with patch("gargli.service.checkpoints.capture", side_effect=OSError("full")):
            run = self.submit("full")
        self.assertEqual((run["current_verdict"], run["stop_reason"], run["next_action"]),
                         ("BLOCKED", "CHECKPOINT_UNAVAILABLE", "stop"))
        self.assertEqual(len([i for i in run["result"]["items"] if i["status"] == "PASS"]), 15)
        self.assertEqual(self.submit("full")["run_id"], run["run_id"])

    def test_existing_unversioned_contract_keeps_signature_until_reviewed(self):
        svc = Service(self.config, self.db)
        original = {"checklist": inputs.checklist(self.checklist), "criteria": svc._criteria()}
        signature = inputs.digest(original)
        svc.history.register(svc.task, signature, original)
        self.assertEqual(svc.register(self.checklist)["contract"], signature)
        first = self.submit("legacy")
        self.assertNotIn("checkpoint", first["result"])
        self.assertNotIn("progress", first["result"])
        approved = svc.register(self.checklist, previous=signature, reason="Use measured repair")
        self.assertNotEqual(approved["contract"], signature)
        self.assertEqual(self.submit("reviewed")["result"]["progress"]["state"], "baseline")

    def test_existing_v1_contract_keeps_policy_and_identity_on_reopening(self):
        svc = Service(self.config, self.db)
        old = {"checklist": inputs.checklist(self.checklist), "criteria": svc._criteria(),
               "repair_policy": {"version": 1, "max_revisions": 12, "patience": 2}}
        signature = inputs.digest(old)
        svc.history.register(svc.task, signature, old)
        self.assertEqual(svc.register(self.checklist)["contract"], signature)
        observed = self.submit("v1")
        self.assertNotIn("coverage_candidate", observed["result"]["progress"])
        with self.assertRaisesRegex(ValueError, "no retained coverage"):
            svc.recover_best(observed["run_id"], self.root.parent / "missing", candidate="coverage")
        current = svc.register(self.checklist, previous=signature, reason="Review coverage repair policy")
        self.assertNotEqual(current["contract"], signature)
        self.assertEqual(svc.history.contract(svc.task)[1]["repair_policy"]["version"], 3)
