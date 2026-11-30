import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from gargli.history import HistoryError
from gargli.inputs import load
from gargli.service import Service


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "login"


class ServiceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "project"
        shutil.copytree(EXAMPLE, self.path)
        self.config = self.path / "gargli.json"
        self.database = self.path / ".gargli" / "history.db"
        self.checklist = load(self.path / "checklist.json")
        self.runner = self.path / "checks/login_test.py"
        self.product = self.path / "product/login.py"
        self.svc = Service(self.config, self.database)

    def register(self):
        self.svc.register(self.checklist)
        snap = self.svc.snapshot()
        self.assertIsNone(snap["issue"])
        return snap

    def submit(self, request="one", snap=None):
        snap = snap or self.svc.snapshot()
        return self.svc.submit(snap["contract"], snap["snapshot"], request)

    def test_api_only_and_historical_pass(self):
        self.register()
        run = self.submit()
        self.assertEqual((run["current_verdict"], run["next_action"]), ("PASSED", "report"))
        self.assertEqual(run["result"]["scope"], ["API"])
        self.assertEqual(self.submit("alias")["run_id"], run["run_id"])
        (self.path / "product/new_file").write_text("untracked")
        status = self.svc.status(run["run_id"])
        self.assertEqual((status["current_verdict"], status["result"]["verdict"]), ("STALE", "PASSED"))

    def test_failure_and_fixed_resubmission(self):
        good = self.product.read_text()
        self.product.write_text(good.replace('"401 Unauthorized", []','"401 Unauthorized", [("Set-Cookie", "bad")]'))
        self.register()
        run = self.submit()
        self.assertEqual((run["current_verdict"], run["next_action"]), ("CHANGES_REQUIRED", "revise"))
        [failure] = [r for r in run["result"]["feedback"] if r["code"] == "CASE_FAILED"]
        self.assertIn("CHECKER_EXIT", [r["code"] for r in run["result"]["items"]])
        self.assertEqual(failure["item"], "AUTH-02")
        self.assertIn("present=True", failure["observed"])
        self.assertTrue(failure["evidence"])
        self.product.write_text(good)
        self.assertEqual(self.submit("fixed")["current_verdict"], "PASSED")

    def test_baseline_change_blocks_until_explicit_revision(self):
        self.register()
        run = self.submit()
        sig = run["contract_digest"]
        self.runner.write_text('print(\'{"cases":[]}\')')
        self.assertEqual(self.submit("weaken")["stop_reason"], "CHECKER_CHANGE_REVIEW_REQUIRED")
        self.assertEqual(self.svc.status(run["run_id"])["current_verdict"], "BLOCKED")
        with self.assertRaises(HistoryError):
            self.svc.register(self.checklist)
        self.svc.register(self.checklist, previous=sig, reason="Operator changed case reporter")
        missing = self.submit("new")
        self.assertEqual(missing["current_verdict"], "UNVERIFIED")
        self.assertEqual(missing["result"]["remaining_items"], ["AUTH-01", "AUTH-02"])
        self.assertEqual(self.svc.status(run["run_id"])["current_verdict"], "STALE")

    def test_stale_before_during_and_symlink(self):
        self.runner.write_text(self.runner.read_text().replace("print(json.dumps", 'with open("product/touched", "a") as f: f.write("x")\nprint(json.dumps'))
        original = self.register()
        run = self.submit()
        self.assertEqual(run["result"]["verdict"], "STALE")
        self.assertEqual(self.submit("stale", original)["state"], "NOT_RUN")
        (self.path / "product/link").symlink_to(self.config)
        self.assertEqual(self.svc.snapshot()["issue"], "TARGET_UNAVAILABLE")

    def test_empty_and_unsupported(self):
        self.checklist["items"] = []
        self.register()
        self.assertEqual(self.submit()["current_verdict"], "NO_CHECKS")

    def test_missing_judgment_and_evidence(self):
        self.checklist["items"][0]["checker"] = "unknown"
        self.checklist["items"][1]["evidence_requirements"] = ["screenshot"]
        self.register()
        run = self.submit()
        self.assertEqual(run["result"]["receipts"], {})
        self.assertEqual([r["code"] for r in run["result"]["items"]], ["UNSUPPORTED_CHECKER", "UNSUPPORTED_EVIDENCE"])

    def test_external_service_has_no_target_binding(self):
        config = load(self.config)
        config["checkers"]["login"]["target_mode"] = "external-service"
        self.config.write_text(json.dumps(config))
        self.svc = Service(self.config, self.database)
        self.register()
        run = self.submit()
        self.assertEqual(run["current_verdict"], "UNVERIFIED")
        self.assertEqual(run["calls"], 0)

    def test_changed_target_repeated_failure_stops(self):
        self.runner.write_text('print(\'{"cases":[{"id":"valid","observed":"wrong response","status":"FAIL"}]}\')')
        self.register()
        self.assertEqual(self.submit()["next_action"], "revise")
        self.product.write_text(self.product.read_text() + "\n")
        run = self.submit("second")
        self.assertEqual((run["next_action"], run["stop_reason"]), ("stop", "REPEATED_FAILURE"))
        self.product.write_text(self.product.read_text() + "\n")
        with self.assertRaisesRegex(HistoryError, "REPEATED_FAILURE"):
            self.submit("third")

    def test_invalid_or_duplicate_contract_and_input(self):
        self.checklist["items"].append(self.checklist["items"][0])
        with self.assertRaisesRegex(ValueError, "duplicate item"):
            self.register()
        self.config.write_text('{"task":"a","task":"b"}')
        with self.assertRaisesRegex(ValueError, "duplicate JSON"):
            Service(self.config, self.database)

    def test_multicheck_drift_stops_dispatch(self):
        cfg = load(self.config)
        cfg["checkers"]["next"] = dict(cfg["checkers"]["login"], argv=["python3", "checks/next.py"])
        (self.path / "checks/next.py").write_text('open("unexpected-execution", "w").close()')
        self.config.write_text(json.dumps(cfg))
        self.checklist["items"][1]["checker"] = "next"
        self.runner.write_text(self.runner.read_text().replace("print(json.dumps", 'Path("product/login.py").write_text("changed")\nprint(json.dumps'))
        self.svc = Service(self.config, self.database)
        self.register()
        run = self.submit()
        self.assertEqual(run["current_verdict"], "STALE")
        self.assertEqual(list(run["result"]["receipts"]), ["login"])
        self.assertFalse((self.path / "unexpected-execution").exists())

    def test_linked_or_untracked_checker_arguments_block_baseline(self):
        cfg = load(self.config)
        link = self.path / "check.py"
        link.symlink_to(self.runner)
        cfg["checkers"]["login"]["argv"][-1] = link.name
        self.config.write_text(json.dumps(cfg))
        self.svc = Service(self.config, self.database)
        with self.assertRaisesRegex(ValueError, "missing from baseline or linked"):
            self.register()
        link.unlink()
        linked_file = self.path / "product/check.py"
        linked_file.write_text(self.runner.read_text())
        cfg["checkers"]["login"]["argv"][-1] = "--file=product/check.py"
        self.config.write_text(json.dumps(cfg))
        self.svc = Service(self.config, self.database)
        with self.assertRaisesRegex(ValueError, "missing from baseline or linked"):
            self.register()

    def test_reserved_directory_nested_in_inventory(self):
        self.register()
        (self.path / "product" / ".golem").mkdir()
        self.assertEqual(self.svc.snapshot()["issue"], "TARGET_UNAVAILABLE")

    def test_runner_invokes_original_path(self):
        import subprocess
        import sys

        # A uv shim can live outside the relocatable base Python's directories.
        # Let venv discover its stdlib from that installation before testing the wrapper.
        subprocess.run([Path(sys.executable).resolve(), "-I", "-m", "venv", "--without-pip",
                        "--symlinks", self.path / "venv"], check=True)
        wrapper = self.path / "venv/bin/python"
        cfg = load(self.config)
        cfg["checkers"]["login"]["argv"][0] = str(wrapper)
        self.config.write_text(json.dumps(cfg))
        self.runner.write_text(self.runner.read_text().replace("print(json.dumps", 'import sys\nassert Path(sys.prefix).samefile("venv")\nprint(json.dumps'))
        self.svc = Service(self.config, self.database)
        self.register()
        self.assertEqual(self.submit()["current_verdict"], "PASSED")

    def test_request_lookup_read_only_after_drift_and_unknown_effect(self):
        self.register()
        run = self.submit()
        self.product.write_text(self.product.read_text() + "\n")
        snap = self.svc.snapshot()
        self.svc.history.begin(self.svc.task, snap["contract"], "lost", snap["snapshot"])
        from gargli.__main__ import main
        import io
        from contextlib import redirect_stdout

        before = self.database.read_bytes()
        for request, state, verdict in (("one", "FINISHED", "STALE"), ("lost", "OUTCOME_UNKNOWN", "UNVERIFIED")):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = main(["--config", str(self.config), "status", "--request-id", request])
            self.assertEqual(rc, 1)
            response = json.loads(out.getvalue())
            self.assertEqual((response["state"], response["current_verdict"], response["next_action"]),
                             (state, verdict, "stop"))
        self.assertEqual(self.database.read_bytes(), before)
        self.assertEqual(run["run_id"], self.svc.history.request_run(self.svc.task, "one"))
        absent = self.path / "absent" / "history.db"
        with redirect_stdout(io.StringIO()):
            rc = main(["--config", str(self.config), "--state", str(absent), "status", "--request-id", "missing"])
        self.assertEqual(rc, 2)
        self.assertFalse(absent.parent.exists())
