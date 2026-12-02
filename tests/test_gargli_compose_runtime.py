"""Exercise registryless image and instance identity over the ordinary MCP submission path."""
import json
import unittest

from gargli import adapters, inputs
from test_gargli_external_service import ExternalServiceFixture, OTHER


class ComposeRuntimeTests(ExternalServiceFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.container_id = "c" * 64
        self.started_at = "2026-12-01T12:00:00.000000000Z"
        instance = inputs.digest([self.container_id, self.started_at, 0])
        scope = dict(environment="dev", deployment_kind="docker-compose-image-config", instance=instance)
        self.checker["service_binding"].update(scope)
        self.identity.update(scope)

    def test_stable_image_and_instance_keep_real_pass_and_failure(self):
        self.prepare(local=True)
        self.server.responses["b"] = (self.identity, 2)
        run = self.submit()
        self.assertEqual(self.statuses(run), ["PASS", "FAIL", "PASS"])
        receipt = run["result"]["receipts"]["remote"]["service_binding"]
        self.assertEqual(receipt["expected"], self.identity)
        self.assertEqual(receipt["before"], receipt["after"])
        for case in run["result"]["items"][:2]:
            self.assertEqual(case["service_attribution"], {"reason": "VERIFIED", "identity": self.identity})
        self.assertEqual(self.server.requests_seen, ["/identity", "/a", "/b", "/identity"])

    def test_restart_or_replacement_invalidates_only_this_checker(self):
        restarted = inputs.digest([self.container_id, "2026-12-01T12:10:00.000000000Z", 1])
        replaced = inputs.digest(["d" * 64, self.started_at, 0])
        for index, (update, code) in enumerate((
            (dict(instance=restarted), "SERVICE_SNAPSHOT_INSTANCE_CHANGED"),
            (dict(instance=replaced), "SERVICE_SNAPSHOT_INSTANCE_CHANGED"),
            (dict(instance=OTHER, deployment=OTHER), "SERVICE_SNAPSHOT_CHANGED"),
            (dict(instance=OTHER, environment="private-location"), "SERVICE_SNAPSHOT_MISMATCH"),
        )):
            with self.subTest(update=update):
                self.prepare(f"replacement-{index}", local=True)
                self.server.probes[1] = {"service_identity": dict(self.identity, **update)}
                run = self.submit()
                self.assertEqual(self.statuses(run), ["UNVERIFIED", "UNVERIFIED", "PASS"])
                for case in run["result"]["items"][:2]:
                    self.assertEqual(case["code"], code)
                    self.assertFalse(case["evidence"])
                self.assertEqual(run["result"]["receipts"]["remote"]["reason"], code)
                self.assertNotIn("private-location", json.dumps(run["result"]))

    def test_mixed_replica_responses_and_missing_instance_do_not_grade_wrong_response(self):
        for index, (identity, code) in enumerate((
            (dict(self.identity, instance=OTHER), "SERVICE_SNAPSHOT_MISMATCH"),
            (dict(self.identity, deployment=OTHER, instance=OTHER), "SERVICE_SNAPSHOT_MISMATCH"),
            ({k: v for k, v in self.identity.items() if k != "instance"}, "SERVICE_SNAPSHOT_UNVERIFIED"),
            ({k: v for k, v in self.identity.items() if k != "snapshot"}, "SERVICE_SNAPSHOT_UNVERIFIED"),
        )):
            with self.subTest(identity=identity):
                self.prepare(f"mixed-{index}", local=True)
                self.server.responses["b"] = (identity, 987654321)
                run = self.submit()
                self.assertEqual(self.statuses(run), ["PASS", "UNVERIFIED", "PASS"])
                case = run["result"]["items"][1]
                self.assertEqual(case["code"], code)
                self.assertFalse(case["evidence"])
                self.assertNotIn("987654321", json.dumps(run["result"]))

    def test_mixed_probe_and_case_evidence_cannot_authenticate_a_business_response(self):
        runner = self.root / "checks/service.py"
        runner.write_text(runner.read_text().replace("            cases.append(row)", """            if case == "b":
                row["service_observation"] = {k: v for k, v in row["service_identity"].items() if k != "snapshot"}
            cases.append(row)"""))
        self.prepare(local=True)
        self.server.responses["b"] = (self.identity, 987654321)
        run = self.submit()
        self.assertEqual(self.statuses(run), ["PASS", "UNVERIFIED", "PASS"])
        case = run["result"]["items"][1]
        self.assertEqual(case["code"], "SERVICE_SNAPSHOT_UNVERIFIED")
        self.assertNotIn("987654321", json.dumps(run["result"]))

    def test_partial_daemon_observations_are_negative_evidence_only(self):
        without_snapshot = {k: v for k, v in self.identity.items() if k != "snapshot"}
        for index, (update, before_code, after_code) in enumerate((
            ({}, "SERVICE_SNAPSHOT_UNVERIFIED", "SERVICE_SNAPSHOT_UNVERIFIED"),
            (dict(instance=OTHER), "SERVICE_SNAPSHOT_MISMATCH", "SERVICE_SNAPSHOT_INSTANCE_CHANGED"),
            (dict(deployment=OTHER, instance=OTHER), "SERVICE_SNAPSHOT_MISMATCH", "SERVICE_SNAPSHOT_CHANGED"),
            (dict(environment="private-location", instance=OTHER), "SERVICE_SNAPSHOT_MISMATCH",
             "SERVICE_SNAPSHOT_MISMATCH"),
            (dict(instance="bad-id"), "SERVICE_SNAPSHOT_UNVERIFIED", "SERVICE_SNAPSHOT_UNVERIFIED"),
            (dict(snapshot=self.identity["snapshot"]), "SERVICE_SNAPSHOT_UNVERIFIED", "SERVICE_SNAPSHOT_UNVERIFIED"),
        )):
            for position, code in enumerate((before_code, after_code)):
                with self.subTest(update=update, position=position):
                    self.prepare(f"negative-{index}-{position}", local=True)
                    self.server.probes[position] = {"service_observation": dict(without_snapshot, **update)}
                    run = self.submit()
                    self.assertEqual(self.statuses(run), ["UNVERIFIED", "UNVERIFIED", "PASS"])
                    self.assertEqual(run["result"]["items"][0]["code"], code)
                    receipt = run["result"]["receipts"]["remote"]
                    self.assertEqual(receipt["reason"], code)
                    phase = receipt["service_binding"][("before", "after")[position]]
                    self.assertIsNone(phase["identity"])
                    self.assertNotEqual(phase["reason"], "VERIFIED")
                    self.assertNotIn("snapshot", phase.get("observation") or {})
                    self.assertNotIn("private-location", json.dumps(receipt))
                    endpoints = ["/identity", "/a", "/b", "/identity"] if position else ["/identity"]
                    self.assertEqual(self.server.requests_seen, endpoints)

    def test_negative_observation_cannot_authorize_previous_binding_protocols(self):
        binding = self.checker["service_binding"]
        for key in ("deployment_kind", "instance"):
            del binding[key]
            del self.identity[key]
        for with_environment in (True, False):
            if not with_environment:
                del binding["environment"]
                del self.identity["environment"]
            with self.subTest(with_environment=with_environment):
                self.prepare(f"legacy-{with_environment}", local=True)
                self.server.probes[0] = {"service_observation": self.identity}
                run = self.submit()
                self.assertEqual(self.statuses(run), ["UNVERIFIED", "UNVERIFIED", "PASS"])
                receipt = run["result"]["receipts"]["remote"]
                self.assertEqual(receipt["reason"], "SERVICE_SNAPSHOT_UNVERIFIED")
                self.assertEqual(receipt["service_binding"]["before"], {"reason": "INVALID_IDENTITY", "identity": None})
                self.assertEqual(self.server.requests_seen, ["/identity"])

    def test_setup_rejects_partial_instance_pins_and_wrong_digest_kind(self):
        binding = self.checker["service_binding"]
        for change in ({"instance": "not-a-digest"}, {"instance": OTHER.upper()}, {"deployment_kind": "oci-manifest"},
                       {"instance": None}, {"environment": None}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                adapters.validate_checker(dict(self.checker, service_binding=dict(binding, **change)))
        for missing in ("environment", "instance", "deployment_kind"):
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                adapters.validate_checker(dict(self.checker, service_binding={k:v for k, v in binding.items() if k != missing}))
