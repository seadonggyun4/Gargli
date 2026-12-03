"""An operator may relocate the bytes of a pinned local checker without restarting a lineage."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from gargli import relocation
from gargli.codex_hook import stop_response
from gargli.mcp_tools import ToolSession
from gargli.service import Service


class ExecutableRelocationTests(unittest.TestCase):
    """Two checkers share one native executable, as independent feature suites can share Node."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.area = Path(temporary.name).resolve()
        self.work = self.area / "work"
        self.work.mkdir()
        self.runner = self.executable("installed")
        self.alternate = self.executable("preserved")
        self.signature = sha256(self.runner.read_bytes()).hexdigest()
        self.distance = self.work / "distance"
        self.distance.write_text("9\n")
        checker = self.work / "check.py"
        checker.write_text(
            "import json, sys\nfrom pathlib import Path\n"
            "case = sys.argv[1]\ndistance = int(Path('distance').read_text())\n"
            "print(json.dumps({'cases': [{'id': case, 'status': 'PASS' if case == 'stable' or distance == 0 "
            "else 'FAIL', 'observed': f'distance {distance}', 'metrics': {'distance': distance}}]}))\n"
        )
        self.config = self.work / "gargli.json"
        self.config.write_text(json.dumps({
            "task": "relocation", "environment": "local", "root": ".", "target": ["distance"],
            "baseline": ["check.py"], "repair": {"max_revisions": 12, "patience": 2},
            "checkers": {key: {"argv": [str(self.runner), "-I", "-B", "check.py", key], "format": "cases-json",
                               "version": "1", "target_mode": "local-process", "timeout_seconds": 120,
                               "progress_metrics": {"distance": {"direction": "minimize", "min_delta": 1}}}
                         for key in ("stable", "pending")}}))
        self.db = self.work / ".gargli" / "history.db"
        self.service = Service(self.config, self.db)
        self.checklist = dict(request="Verify each observed case", include=["API"], exclude=["UI"], items=[
            {"id": f"case-{i}", "expectation": "matches reference", "basis": "original",
             "checker": "stable" if i < 21 else "pending", "case": "stable" if i < 21 else "pending",
             "evidence_requirements": ["case_result"]} for i in range(46)])
        self.contract = self.service.register(self.checklist)["contract"]

    def executable(self, location, source=sys.executable):
        # A small portable native stand-in exercises real exec without bundling Node in the test suite.
        destination = self.area / location / "node"
        destination.parent.mkdir()
        shutil.copyfile(source, destination)
        destination.chmod(0o700)
        return destination

    def drift(self, executable):
        shutil.copyfile(shutil.which("false"), executable)
        executable.chmod(0o700)

    def relocate(self, *, approved=None, **changes):
        args = dict(contract=self.contract, original=str(self.runner), replacement=str(self.alternate),
                    sha256=self.signature, reason="operator verified archived bytes")
        return self.service.relocate_executable(**(args | changes), approved=approved)

    def select(self):
        return self.relocate(approved=self.relocate()["review_sha256"])

    def tables(self):
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as db:
            return {table: db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                    for table in ("contracts", "lineages", "runs", "requests")}

    def submit(self, request):
        snapshot = self.service.snapshot()
        self.assertIsNone(snapshot["issue"])
        return self.service.submit(self.contract, snapshot["snapshot"], request)

    def operator(self, *tail):
        cmd = [sys.executable, "-m", "gargli", "--config", str(self.config), *map(str, tail)]
        done = subprocess.run(cmd, capture_output=True, text=True, check=True)
        return json.loads(done.stdout)

    def test_ninth_receipt_and_all_four_remaining_repairs_survive_real_dispatch(self):
        for n in range(1, 10):
            self.distance.write_text(f"{11 - n}\n")
            previous = self.submit(f"r{n}")
            self.assertEqual(previous["next_action"], "revise")
        progress = previous["result"]["progress"]
        self.assertEqual((previous["attempt"], progress["passed"], previous["remaining_revisions"]), (9, 21, 4))
        before = self.tables()
        snapshot = self.service.snapshot()
        original_status = self.service.status(previous["run_id"])
        self.drift(self.runner)
        mcp = ToolSession(self.config)
        self.assertEqual(mcp.call("gargli_status", {})["issue"], "CHECKER_CHANGE_REVIEW_REQUIRED")
        args = ("relocate-executable", "--contract", self.contract, "--from", self.runner, "--to", self.alternate,
                "--sha256", self.signature, "--reason", "operator verified archived bytes")
        db_bytes = self.db.read_bytes()
        preview = self.operator(*args)
        self.assertFalse(preview["applied"])
        self.assertCountEqual(preview["checkers"], ["pending", "stable"])
        self.assertEqual(self.db.read_bytes(), db_bytes)
        approval = self.operator(*args, "--apply", preview["review_sha256"])
        self.assertTrue(approval["applied"])
        inspection = self.operator("executable-relocations")
        self.assertEqual(inspection["contract"], self.contract)
        self.assertEqual(len(inspection["relocations"]), 1)
        self.assertEqual(self.tables(), before)
        current = mcp.call("gargli_status", {})
        self.assertEqual((current["contract"], current["snapshot"], current["issue"]),
                         (self.contract, snapshot["snapshot"], None))
        self.assertEqual(current["time_budget"]["remaining_seconds"], 1440)
        status = mcp.call("gargli_status", {"run_id": previous["run_id"]})
        self.assertEqual(status["next_action"], "revise")
        self.assertEqual(status["result"]["progress"], original_status["result"]["progress"])
        self.assertEqual(status["repair_guidance"], original_status["repair_guidance"])
        event = dict(hook_event_name="Stop", session_id="new", turn_id="one", cwd=str(self.work))
        database_after_selection = self.db.read_bytes()
        self.assertEqual(stop_response(event, self.config, self.contract)["decision"], "block")
        self.assertEqual(self.db.read_bytes(), database_after_selection)
        self.assertEqual(len(self.operator("executable-relocations")["relocations"]), 1)

        self.distance.write_text("1\n")
        args = dict(contract=self.contract, snapshot=mcp.call("gargli_status", {})["snapshot"], request_id="r10")
        resumed = mcp.call("gargli_submit", args)
        self.assertEqual(resumed["attempt"], 10)
        for receipt in resumed["result"]["receipts"].values():
            self.assertEqual(receipt["executable_relocation"], {
                "replacement": str(self.alternate), "review_sha256": preview["review_sha256"],
                "sha256": self.signature})
        advanced = resumed["result"]["progress"]
        self.assertEqual((advanced["passed"], resumed["remaining_revisions"], advanced["compared_to_run_id"]),
                         (21, 3, previous["run_id"]))
        self.assertEqual(mcp.call("gargli_submit", args)["run_id"], resumed["run_id"])
        # The old executable is still a different program that cannot produce these passing receipts.
        self.assertNotEqual(sha256(self.runner.read_bytes()).hexdigest(), self.signature)
        self.distance.write_text("0\n")
        completed = self.submit("r11")
        self.assertEqual((completed["attempt"], completed["current_verdict"]), (11, "PASSED"))
        self.assertEqual(self.tables()["runs"][:9], before["runs"])
        self.assertEqual(self.tables()["contracts"], before["contracts"])

    def test_invalid_sources_and_unreviewed_arguments_cannot_select_a_runner(self):
        self.drift(self.runner)
        inside = self.work / "node"
        shutil.copyfile(self.alternate, inside)
        inside.chmod(0o700)
        link = self.area / "sym" / "node"
        link.parent.mkdir()
        link.symlink_to(self.alternate)
        wrong = self.executable("wrong", shutil.which("false"))
        nonexec = self.executable("nonexec")
        nonexec.chmod(0o600)
        writable = self.executable("writable")
        writable.chmod(0o777)
        for changes in [{"contract": "f"*64}, {"sha256": "0"*64}, {"reason": " "},
                        {"original": str(self.alternate)}, {"replacement": str(self.runner)},
                        {"replacement": str(inside)}, {"replacement": str(link)},
                        {"replacement": str(wrong)}, {"replacement": str(nonexec)},
                        {"replacement": str(writable)}, {"replacement": "relative/node"},
                        {"replacement": str(self.area / "missing/node")}]:
            with self.subTest(changes=changes), self.assertRaises((ValueError, OSError)):
                self.relocate(**changes)
        session = ToolSession(self.config)
        with self.assertRaises(ValueError):
            session.call("gargli_relocate_executable", {})
        with self.assertRaises(ValueError):
            session.call("gargli_status", {"replacement": str(self.alternate)})
        self.assertEqual(session.call("gargli_status", {})["issue"], "CHECKER_CHANGE_REVIEW_REQUIRED")
        self.assertEqual(self.operator("executable-relocations")["relocations"], [])

    def test_review_token_uses_exact_path_reason_and_current_bytes_at_apply(self):
        self.drift(self.runner)
        second = self.executable("another")
        token = self.relocate()["review_sha256"]
        before = self.tables()
        for changes in ({"replacement": str(second)}, {"reason": "a different operator review"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.relocate(approved=token, **changes)
        self.drift(self.alternate)
        with self.assertRaises(ValueError):
            self.relocate(approved=token)
        self.assertEqual(self.tables(), before)
        self.assertEqual(self.operator("executable-relocations")["relocations"], [])

    def test_after_selection_drift_duplicate_and_unrelated_baseline_stay_bounded(self):
        self.drift(self.runner)
        token = self.relocate()["review_sha256"]
        self.relocate(approved=token)
        self.relocate(approved=token)
        self.assertEqual(len(self.operator("executable-relocations")["relocations"]), 1)
        cached = self.service.snapshot()
        before = self.tables()
        checker = self.work / "check.py"
        script = checker.read_bytes()
        checker.write_bytes(script + b"\n# unrelated edit\n")
        self.assertEqual(self.service.snapshot()["issue"], "CHECKER_CHANGE_REVIEW_REQUIRED")
        checker.write_bytes(script)
        self.assertIsNone(self.service.snapshot()["issue"])
        self.drift(self.alternate)
        blocked = self.service.submit(self.contract, cached["snapshot"], "blocked")
        self.assertEqual((blocked["state"], blocked["stop_reason"]), ("NOT_RUN", "CHECKER_CHANGE_REVIEW_REQUIRED"))
        self.assertEqual(self.tables(), before)

    def test_staged_executable_keeps_the_verified_bytes_through_source_replacement(self):
        self.drift(self.runner)
        self.select()
        record = self.service.executable_relocations()["relocations"][0]
        with relocation.staged(record, self.work) as executable:
            staged = Path(executable)
            self.assertFalse(staged.is_relative_to(self.work))
            self.assertNotEqual(staged, self.alternate)
            self.assertEqual(staged.stat().st_mode & 0o777, 0o500)
            self.drift(self.alternate)
            self.assertEqual(sha256(staged.read_bytes()).hexdigest(), self.signature)
            child = subprocess.run([executable, "-I", "-B", "check.py", "stable"],
                                   cwd=self.work, capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(child.stdout)["cases"][0]["status"], "PASS")
        self.assertFalse(staged.exists())
        self.assertEqual(self.service.snapshot()["issue"], "CHECKER_CHANGE_REVIEW_REQUIRED")

    def test_unavailable_staging_is_recorded_without_failing_the_product(self):
        self.drift(self.runner)
        self.select()
        # A TMPDIR underneath the candidate could let the project replace the verified executable.
        with patch("gargli.relocation.tempfile.gettempdir", return_value=str(self.work)):
            result = self.submit("cannot-stage")
        self.assertEqual(result["result"]["issue"], "CHECKER_STAGING_UNAVAILABLE")
        self.assertEqual(result["current_verdict"], "BLOCKED")
        self.assertEqual(result["next_action"], "stop")
        self.assertTrue(all(row["status"] == "UNVERIFIED" for row in result["result"]["items"]))
        self.assertFalse(result["result"]["receipts"])
        self.assertEqual(self.service.history.request_run("relocation", "cannot-stage"), result["run_id"])

    def test_selection_is_refused_during_an_unsettled_submission(self):
        snap = self.service.snapshot()["snapshot"]
        self.drift(self.runner)
        token = self.relocate()["review_sha256"]
        started, _ = self.service.history.begin("relocation", self.contract, "in-flight", snap, seconds=240)
        self.assertTrue(started)
        before = self.tables()
        with self.assertRaisesRegex(ValueError, "OUTCOME_UNKNOWN"):
            self.relocate(approved=token)
        self.assertEqual(self.operator("executable-relocations")["relocations"], [])
        self.assertEqual(self.tables(), before)

    def test_relocation_does_not_renew_the_thirteenth_submission_ceiling(self):
        for attempt in range(1, 14):
            self.distance.write_text(f"{20 - attempt}\n")
            if attempt == 10:
                self.drift(self.runner)
                self.select()
            run = self.submit(f"r{attempt}")
            self.assertEqual(run["attempt"], attempt)
            self.assertEqual(run["remaining_revisions"], 13 - attempt)
            self.assertEqual(run["result"]["progress"]["passed"], 21)
        self.assertEqual((run["next_action"], run["stop_reason"]), ("stop", "REVISION_LIMIT"))
        self.distance.write_text("0\n")
        with self.assertRaisesRegex(ValueError, "REVISION_LIMIT"):
            self.submit("over-limit")
        self.assertEqual(len(self.tables()["runs"]), 13)

    def test_old_operator_plan_is_denied_after_a_real_contract_change(self):
        token = self.relocate()["review_sha256"]
        new = self.service.register(dict(self.checklist, request="revised intent"),
                                    previous=self.contract, reason="operator changed scope")["contract"]
        self.assertNotEqual(new, self.contract)
        with self.assertRaisesRegex(ValueError, "STALE_CONTRACT"):
            self.relocate(approved=token)
        self.assertEqual(self.operator("executable-relocations")["relocations"], [])

    def test_two_operators_competing_for_one_contract_do_not_overwrite_the_selection(self):
        self.drift(self.runner)
        alternatives = [self.alternate, self.executable("alternative")]
        plans = [(p, self.relocate(replacement=str(p))["review_sha256"]) for p in alternatives]
        gate = Barrier(2, timeout=10)
        def apply(plan):
            runner, token = plan
            service = Service(self.config, self.db)
            gate.wait()
            try:
                service.relocate_executable(self.contract, str(self.runner), str(runner), self.signature,
                                            "operator verified archived bytes", approved=token)
                return True
            except ValueError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(apply, plans), [True, False])
        self.assertEqual(len(self.operator("executable-relocations")["relocations"]), 1)


if __name__ == "__main__":
    unittest.main()
