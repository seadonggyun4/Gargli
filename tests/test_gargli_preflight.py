"""Preflight takes an offline, non-reserving look at the actual submission inputs."""
from datetime import datetime, timedelta, timezone
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gargli.preflight import inspect_readiness
from gargli.service import Service


def put(path, obj):
    path.write_text(json.dumps(obj))


class PreflightTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.conf = self.root / "config.json"
        self.db = self.root / ".gargli" / "history.db"
        self.evid = self.root / "evidence.json"
        (self.root / "product.txt").write_text("build input")
        (self.root / "check.py").write_text("raise RuntimeError('must not execute')")
        self.binding = {"service": "demo", "deployment": "d"*64, "probe_timeout_seconds": 3}
        base = dict(format="cases-json", version="1", argv=[sys.executable, "check.py"], timeout_seconds=10)
        self.config = dict(task="task", root=".", target=["product.txt"], baseline=["check.py"], environment="dev",
                           checkers={"remote":dict(base, target_mode="external-service", service_binding=self.binding),
                                     "local":dict(base, target_mode="local-process")},
                           preflight={"evidence_file":"evidence.json","requirements":{
                               "business":{"role":"demo-role","jurisdiction":"demo-area","fixture":"demo-fixture"}}})
        self.checklist = dict(request="Verify prerequisites", include=["api"], exclude=[],
                              items=[dict(id=i, case=i, checker=c, expectation="ok", basis="test",
                                          evidence_requirements=["case_result"]) for i,c in
                                     [("business","remote"),("independent","local")]])
        put(self.conf, self.config)

    def register(self):
        put(self.conf, self.config)
        service = Service(self.conf, self.db)
        service.register(self.checklist)
        snap = service.snapshot()
        now = datetime.now(timezone.utc)
        self.identity = dict(service="demo", environment="dev", deployment="d"*64, snapshot=snap["snapshot"])
        self.evidence = dict(version=1, task="task", contract=snap["contract"], snapshot=snap["snapshot"],
                             observed_at=(now-timedelta(minutes=2)).isoformat(),
                             expires_at=(now+timedelta(minutes=20)).isoformat(), source_digest="e"*64,
                             items={"business":dict(service_identity=self.identity,account=dict(
                                 role="demo-role",jurisdiction="demo-area",available=True),
                                 fixture=dict(id="demo-fixture",synthetic=True,isolated=True,available=True))})
        put(self.evid, self.evidence)
        return service

    def passed(self):
        return {"verdict": "PASSED", "items": [dict(i, status="PASS", code="CASE_PASSED") for i in self.checklist["items"]]}

    def inspect(self, **kwargs):
        with patch("subprocess.Popen", side_effect=AssertionError("checker called")), \
                patch("socket.socket", side_effect=AssertionError("network called")):
            return inspect_readiness(self.conf, self.db, **kwargs)

    def history_files(self):
        return {p.name:(hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns) for p in
                self.db.parent.iterdir() if p.is_file()} if self.db.parent.exists() else {}

    def test_offline_ready_no_checker_registration_or_reservation(self):
        service = self.register()
        before = self.history_files()
        report = self.inspect()
        self.assertTrue(report["ready"], report)
        self.assertEqual(report["observation_scope"], "offline_advisory")
        self.assertEqual(report["budget"]["calls"]["required"], 4)
        self.assertEqual(report["budget"]["seconds"]["required"], 26)
        self.assertEqual(report["evidence_reference"]["source_digest"], "e"*64)
        self.assertEqual(self.history_files(), before)
        self.assertEqual(service.history.time_budget("task")["last_run_id"], None)
        wire = json.dumps(report)
        for secret in ("demo-area","demo-role","demo-fixture", self.evid.as_posix(),self.identity["deployment"]):
            self.assertNotIn(secret,wire)

    def test_item_scope_failures_preserve_independent_readiness(self):
        self.register()
        row = self.evidence["items"]["business"]
        row["account"].update(role="incorrect", jurisdiction="wrong")
        row["fixture"]["isolated"] = False
        row["service_identity"]["deployment"] = "e"*64
        put(self.evid,self.evidence)
        report = self.inspect()
        self.assertFalse(report["ready"])
        self.assertEqual(set(report["items"][0]["issues"]),
                         {"JURISDICTION_MISMATCH","ROLE_MISMATCH","FIXTURE_NOT_ISOLATED_SYNTHETIC","SERVICE_SCOPE_UNVERIFIED"})
        self.assertTrue(report["items"][1]["ready"])
        self.assertTrue(report["remediation"].get("ROLE_MISMATCH"))
        row["account"] = {"token":"never-expose-me"}
        row["fixture"]["available"] = False
        put(self.evid,self.evidence)
        report = self.inspect()
        self.assertIn("ACCOUNT_UNVERIFIED", report["items"][0]["issues"])
        self.assertIn("FIXTURE_UNVERIFIED", report["items"][0]["issues"])
        self.assertNotIn("never-expose-me",json.dumps(report))

    def test_evidence_freshness_and_wrong_snapshot_contract(self):
        self.register()
        now = datetime.now(timezone.utc)
        for update, code in [({"contract":"9"*64},"EVIDENCE_SCOPE_MISMATCH"),
                             ({"snapshot":"9"*64},"EVIDENCE_SCOPE_MISMATCH"),({"task":"other"},"EVIDENCE_SCOPE_MISMATCH"),
                             ({"observed_at":(now+timedelta(minutes=1)).isoformat()},"EVIDENCE_STALE"),
                             ({"expires_at":now.isoformat()},"EVIDENCE_STALE"),
                             ({"expires_at":(now+timedelta(days=2)).isoformat()},"EVIDENCE_STALE"),
                             ({"source_digest":True},"EVIDENCE_INVALID"),({"extra":"private"},"EVIDENCE_INVALID")]:
            with self.subTest(update=update):
                put(self.evid, dict(self.evidence, **update))
                report = self.inspect()
                self.assertFalse(report["ready"])
                self.assertEqual(report["items"][0]["issues"],[code])
                self.assertTrue(report["items"][1]["ready"])
        self.evid.unlink()
        self.assertIn("EVIDENCE_UNAVAILABLE",self.inspect()["items"][0]["issues"])

    def test_legacy_local_ready_external_requires_opt_in_and_declaration(self):
        del self.config["preflight"]
        del self.config["checkers"]["remote"]["service_binding"]
        self.register()
        report = self.inspect()
        self.assertFalse(report["ready"])
        self.assertTrue(report["items"][1]["ready"])
        self.assertEqual(set(report["items"][0]["issues"]),{"PREREQUISITES_UNDECLARED","SERVICE_SNAPSHOT_UNVERIFIED"})
        self.assertEqual(report["budget"]["calls"]["required"],1)

    def test_explicit_empty_external_declaration_still_requires_identity(self):
        self.config["preflight"]["requirements"]={"business":{}}
        self.register()
        self.evidence["items"]["business"]={}
        put(self.evid,self.evidence)
        self.assertEqual(self.inspect()["items"][0]["issues"],["SERVICE_SCOPE_UNVERIFIED"])
        self.evidence["items"]["business"]={"service_identity":self.identity}
        put(self.evid,self.evidence)
        self.assertTrue(self.inspect()["ready"])

    def test_unregistered_missing_or_changed_does_not_create_state(self):
        self.assertFalse(self.inspect()["ready"])
        self.assertFalse(self.db.parent.exists())
        service=Service(self.conf,self.db)
        original=self.history_files()
        self.assertEqual(self.inspect()["issues"],["UNKNOWN_CONTRACT"])
        self.assertEqual(self.history_files(),original)
        service.register(self.checklist)
        self.assertIn("CONFIG_CHANGED",self.inspect(expected_config_digest="9"*64)["issues"])
        (self.root/"check.py").write_text("REVIEW")
        report=self.inspect()
        self.assertEqual(report["issues"],["CHECKER_CHANGE_REVIEW_REQUIRED"])
        self.assertFalse(any(item["ready"] for item in report["items"]))
        self.assertIsNone(report["budget"])

    def test_wal_reservations_are_visible_without_mutating_any_source_sidecar(self):
        service=self.register()
        with sqlite3.connect(self.db) as writer:
            self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0],"wal")
            writer.execute("BEGIN")
            writer.execute("SELECT * FROM lineages").fetchall()
            head,_=service.history.contract("task")
            _, run=service.history.begin("task",head,"before","other",seconds=100,calls=8)
            service.history.finish(run["run_id"],self.passed(),failures=[])
            before=self.history_files()
            self.assertIn("history.db-wal",before)
            report=self.inspect()
            self.assertTrue(report["ready"], report)
            self.assertEqual(report["budget"]["seconds"]["used"],100)
            self.assertEqual(report["budget"]["calls"]["used"],8)
            self.assertEqual(before,self.history_files())
        writer.close()

    def test_missing_and_racing_history_is_conservative(self):
        self.register()
        with patch("gargli.preflight._HISTORY_LIMIT", 16):
            self.assertEqual(self.inspect()["issues"],["PREFLIGHT_HISTORY_LIMIT"])
        hot=self.db.with_name(self.db.name+"-journal")
        hot.write_text("pending")
        self.assertEqual(self.inspect()["issues"],["HISTORY_BUSY"])
        hot.unlink()
        self.db.with_name(self.db.name+"-wal").symlink_to(self.evid)
        self.assertEqual(self.inspect()["issues"],["UNSAFE_PREFLIGHT_FILE"])

    def test_time_budget_5129_and_5130_use_native_cumulative_cost(self):
        self.config["checkers"]={f"check{i}":dict(self.config["checkers"]["local"],timeout_seconds=265)
                                 for i in range(6)}
        self.checklist["items"]=[dict(self.checklist["items"][1],id=f"i{i}",checker=f"check{i}") for i in range(6)]
        self.config["preflight"]["requirements"]={}
        svc=self.register()
        contract,_=svc.history.contract("task")
        _,run=svc.history.begin("task",contract,"prior","other",seconds=3540,calls=9)
        svc.history.finish(run["run_id"],self.passed(),failures=[])
        for prev, revision, limit, deficit in [(3600,0,5129,1),(5129,1,5130,0)]:
            svc.history.set_time_budget("task",contract=contract,expected_limit=prev,expected_used=3540,
                                        expected_revision=revision,new_limit=limit,change_id=f"limit{limit}",reason="test")
            before=self.history_files()
            report=self.inspect()
            self.assertEqual(report["budget"]["seconds"], dict(limit=limit,used=3540,remaining=limit-3540,
                                                              required=1590,shortfall=deficit))
            self.assertEqual(report["ready"], deficit==0,report)
            self.assertEqual(before,self.history_files())

    def test_call_and_attempt_budget_replay_and_unknown_outcome(self):
        svc=self.register()
        contract,_=svc.history.contract("task")
        _,run=svc.history.begin("task",contract,"first",self.evidence["snapshot"],seconds=1,calls=1,
                                max_revisions=0,max_calls=3,max_requests=1)
        before=self.history_files()
        report=self.inspect()
        self.assertEqual(set(report["issues"]),{"OUTCOME_UNKNOWN","SNAPSHOT_ALREADY_SUBMITTED","CALL_BUDGET",
                                                "REVISION_LIMIT","REQUEST_BUDGET"})
        self.assertEqual(report["budget"]["calls"]["shortfall"],2)
        self.assertEqual(before,self.history_files())
        svc.history.finish(run["run_id"],self.passed(),failures=[])
        self.assertIn("SNAPSHOT_ALREADY_SUBMITTED",self.inspect()["issues"])

    def test_explicit_requirements_snapshot_and_safe_file_selection(self):
        self.config["preflight"]["requirements"]["typo"]={}
        self.register()
        report=self.inspect()
        self.assertEqual(report["issues"],["UNKNOWN_PREREQUISITE_ITEM"])
        self.evid.unlink()
        self.evid.symlink_to(self.root/"product.txt")
        self.assertIn("EVIDENCE_PATH_UNSAFE",self.inspect()["items"][0]["issues"])
        self.assertNotIn(self.root.as_posix(),json.dumps(self.inspect()))

    def test_cli_and_mcp_return_same_offline_decision(self):
        from gargli.__main__ import main
        from gargli.mcp_tools import ToolSession

        self.register()
        before = self.history_files()
        with redirect_stdout(io.StringIO()) as output:
            exit_code = main(["--config", str(self.conf), "preflight"])
        cli = json.loads(output.getvalue())
        mcp = ToolSession(self.conf).call("gargli_status", {"preflight": True})
        self.assertEqual(exit_code, 0)
        self.assertEqual(cli, mcp)
        self.assertTrue(mcp["ready"])
        self.assertEqual(self.history_files(), before)

    def test_input_change_during_inspection_cannot_report_ready(self):
        self.register()
        from gargli import preflight
        original = preflight._read_evidence

        def replace_target(*args):
            result = original(*args)
            (self.root / "product.txt").write_text("changed")
            return result

        with patch.object(preflight, "_read_evidence", side_effect=replace_target):
            report = self.inspect()
        self.assertFalse(report["ready"])
        self.assertEqual(report["issues"], ["TARGET_CHANGED"])

    def test_compose_attestation_requires_exact_instance_and_image_kind_before_qa(self):
        self.binding.update(deployment_kind="docker-compose-image-config", instance="1" * 64, environment="dev")
        self.register()
        identity = dict(self.identity, deployment_kind=self.binding["deployment_kind"], instance=self.binding["instance"])
        before = self.history_files()
        for observed, ready in (
                (identity, True),
                (self.identity, False),
                (dict(identity, instance="f" * 64), False),
                (dict(identity, deployment_kind="wrong"), False),
                ({key: value for key, value in identity.items() if key != "snapshot"}, False)):
            with self.subTest(observed=observed):
                self.evidence["items"]["business"]["service_identity"] = observed
                put(self.evid, self.evidence)
                report = self.inspect()
                self.assertEqual(report["ready"], ready)
                self.assertEqual(report["items"][0]["issues"], [] if ready else ["SERVICE_SCOPE_UNVERIFIED"])
                self.assertTrue(report["items"][1]["ready"])
                self.assertEqual(report["budget"]["seconds"]["required"], 26)
                self.assertEqual(before, self.history_files())
