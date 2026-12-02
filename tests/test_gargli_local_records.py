"""Local build, deployment and run records are fresh private files, not live QA state."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gargli import deployment
from gargli.history import History, HistoryError


class LocalRecordTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.checkout = self.base / "checkout"
        self.checkout.mkdir()
        self.product = self.checkout / "product"
        self.product.mkdir()
        (self.product / "index.html").write_text("hello world")
        (self.checkout / "checks").mkdir()
        self.config_path = self.base / "operator.json"
        self.config = dict(task="sample", root="checkout", target=["product"], baseline=["checks"],
                           environment="local", checkers={})
        self.config_path.write_text(json.dumps(self.config))
        self.db = self.base / ".gargli" / "history.db"
        self.output = self.checkout / ".gargli" / "exports" / "run.json"

    def capture(self, path, **kw):
        return deployment.build_capture(self.config_path, service="site", environment="dev", output=path, **kw)

    def export(self, run_id, path=None):
        return deployment.export_run(self.config_path, self.db, run_id, output=path or self.output)

    def run_receipt(self, task="sample", finish=True):
        history = History(self.db)
        history.register(task, "c" * 64, {"scope": "registered"})
        _, run = history.begin(task, "c" * 64, "request", "d" * 64, calls=3, seconds=35)
        if finish:
            result = {"verdict": "UNVERIFIED", "scope": ["API"], "receipts": {
                "service": {"reason": "SERVICE_SNAPSHOT_CHANGED"}},
                      "items": [{"id": "API-01", "status": "UNVERIFIED"}],
                      "service_observation_scope": "during_run_only"}
            history.finish(run["run_id"], result, failures=[])
        return history, history.status(run["run_id"])

    def history_files(self):
        return {p.name: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
                for p in self.db.parent.iterdir() if p.is_file()}

    def test_project_build_and_operator_deployment_locations(self):
        capture_path = self.checkout / ".gargli" / "builds" / "release.json"
        start = self.capture(capture_path)
        destination = self.base / ".gargli" / "deployments" / "release.json"
        bundle = self.base / "bundle"
        bundle.write_bytes(b"delivered bundle")
        artifact = hashlib.sha256(bundle.read_bytes()).hexdigest()
        release = deployment.deployment_bind(self.config_path, service="site", environment="dev",
                                             capture=capture_path, capture_sha256=start["capture_sha256"],
                                             kind="static-bundle", artifact=bundle, deployed_digest="sha256:" + artifact,
                                             output=destination)
        self.assertEqual(json.loads(destination.read_text()), {"service_identity": release["service_identity"]})
        self.assertEqual(start["snapshot"], release["service_identity"]["snapshot"])
        for path in (destination, capture_path):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.db.exists())

    def test_protected_inputs_wrong_area_and_links(self):
        elsewhere = self.base / "outside"
        elsewhere.mkdir()
        (self.checkout / "shortcut").symlink_to(elsewhere, target_is_directory=True)
        explicit_state = self.base / "custom-history.sqlite"
        self.config["preflight"] = {"requirements": {}, "evidence_file": "ready.json"}
        self.config_path.write_text(json.dumps(self.config))
        for where in (self.checkout / ".gargli" / "exports" / "misplaced.json",
                      self.checkout / "product" / "build.json",
                      self.checkout / "checks" / "baseline.json",
                      self.base / ".gargli" / "history.db",
                      self.base / ".gargli" / "builds" / "other.db-wal",
                      explicit_state, Path(str(explicit_state) + "-journal"),
                      self.base / "custom-history.sqlite.checkpoints" / "sample",
                      self.base / "ready.json", self.config_path,
                      elsewhere / ".gargli" / "builds" / "unexpected.json",
                      self.checkout / "shortcut" / "nested" / "new.json"):
            with self.subTest(path=where), self.assertRaises((OSError, ValueError)):
                self.capture(where, state_path=explicit_state)
        self.assertFalse(self.db.exists())
        self.assertFalse(explicit_state.exists())
        self.assertFalse((elsewhere / "nested").exists())
        area = self.checkout / ".gargli"
        area.mkdir()
        (area / "builds").symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.capture(area / "builds" / "spoof.json")
        self.assertFalse((elsewhere / "spoof.json").exists())

    def test_unsettled_and_historical_runs_preserved_no_new_reservations(self):
        history, run = self.run_receipt()
        new_contract = "b" * 64
        history.register("sample", new_contract, {"scope": "revision"}, previous=run["contract_digest"],
                         reason="operator revision")
        _, uncertain = history.begin("sample", new_contract, "next", "e" * 64, calls=4, seconds=40)
        before = self.history_files()
        with patch("socket.socket", side_effect=AssertionError("network")), \
                patch("subprocess.Popen", side_effect=AssertionError("checker")):
            result = self.export(run["run_id"])
            target = self.base / "uncertain.json"
            self.export(uncertain["run_id"], target)
        copied = json.loads(self.output.read_bytes())
        self.assertEqual(copied["contract"], run["contract_digest"])
        self.assertEqual(copied["snapshot"], run["input_digest"])
        self.assertEqual(copied["result"], run["result"])
        self.assertEqual((copied["reserved_calls"], copied["reserved_seconds"]), (3, 35))
        self.assertEqual(copied["observation_scope"], "recorded_run_only")
        self.assertNotIn("current_verdict", copied)
        self.assertEqual(result["export_sha256"], hashlib.sha256(self.output.read_bytes()).hexdigest())
        unknown = json.loads(target.read_bytes())
        self.assertEqual((unknown["state"], unknown["stop_reason"]), ("OUTCOME_UNKNOWN", "OUTCOME_UNKNOWN"))
        self.assertIsNone(unknown["result"])
        self.assertEqual(before, self.history_files())
        self.assertEqual(history.time_budget("sample")["used_seconds"], 75)
        with self.assertRaises(FileExistsError):
            self.export(run["run_id"])
        self.assertEqual(before, self.history_files())

    def test_export_missing_history_and_wrong_task_leave_no_new_files(self):
        with self.assertRaisesRegex(HistoryError, "HISTORY_UNAVAILABLE"):
            self.export("missing")
        self.assertFalse(self.db.parent.exists())
        self.assertFalse(self.output.parent.exists())
        _, run = self.run_receipt("different")
        for key in (run["run_id"], "nonexistent"):
            with self.subTest(run=key), self.assertRaisesRegex(HistoryError, "UNKNOWN_RUN"):
                self.export(key)
        self.assertFalse(self.output.exists())
        self.assertFalse(self.output.parent.exists())

    def test_private_history_snapshot_sees_uncheckpointed_wal_run(self):
        history = History(self.db)
        history.register("sample", "c" * 64, {"scope":"old"})
        writer = sqlite3.connect(self.db)
        self.addCleanup(writer.close)
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("BEGIN")
        writer.execute("SELECT * FROM contracts").fetchall()
        _, pending = history.begin("sample", "c"*64, "open", "s"*64, calls=1, seconds=20)
        before = self.history_files()
        self.assertIn("history.db-wal", before)
        self.export(pending["run_id"])
        self.assertEqual(json.loads(self.output.read_text())["state"], "OUTCOME_UNKNOWN")
        self.assertEqual(before, self.history_files())

    def test_concurrent_export_publishes_once_to_private_file(self):
        _, run = self.run_receipt()
        with ThreadPoolExecutor(max_workers=3) as pool:
            calls = [pool.submit(self.export, run["run_id"]) for _ in range(3)]
        self.assertEqual(sum(c.exception() is None for c in calls), 1)
        self.assertTrue(all(c.exception() is None or isinstance(c.exception(), FileExistsError) for c in calls))
        self.assertEqual(set(os.listdir(self.output.parent)), {"run.json"})
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
