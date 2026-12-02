"""Exercise deployment-bound QA against a disposable loopback HTTP service."""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import sys
import unittest
from unittest.mock import patch

from gargli import adapters, inputs
from gargli.codex_hook import stop_response
from gargli.mcp_tools import ToolSession


# The checker derives identity from the service that produced each response.
# Only the fixed origin is in argv; no expected snapshot is sent to the server.
CHECKER = '''import json, os, sys
from urllib.request import urlopen

origin = sys.argv[1]
if os.environ["GARGLI_SERVICE_PHASE"] == "identity":
    with urlopen(origin + "/identity", timeout=2) as reply:
        sys.stdout.buffer.write(reply.read())
else:
    assert os.environ["GARGLI_SERVICE_PHASE"] == "check"
    cases = []
    for case in ("a", "b"):
        with urlopen(origin + "/" + case, timeout=2) as reply:
            value = json.load(reply)["value"]
            row = {"id": case, "status": "PASS" if value == 1 else "FAIL",
                   "observed": "value=" + str(value)}
            header = reply.headers.get("X-Fixture-Identity")
            if header:
                row["service_identity"] = json.loads(header)
            cases.append(row)
    print(json.dumps({"cases": cases}))
'''

DEPLOYMENT = "a" * 64
OTHER = "b" * 64


def item(case, checker):
    return {"id": case, "checker": checker, "case": case, "expectation": "value is 1",
            "basis": "fixture specification", "evidence_requirements": ["case_result"]}


class FixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        server = self.server
        server.requests_seen.append(self.path)
        headers = {}
        if self.path == "/identity":
            if server.identity_gate:
                reached, release = server.identity_gate
                reached.set()
                release.wait(5)
            payload = server.probes.pop(0)
            if payload is None:
                self.send_error(503)
                return
            # Bytes allow malformed or oversized probe output as well as JSON.
            body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        elif self.path in ("/a", "/b"):
            identity, value = server.responses[self.path[1:]]
            if identity is not None:
                headers["X-Fixture-Identity"] = json.dumps(identity)
            body = json.dumps({"value": value}).encode()
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class ExternalServiceFixture:
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for folder in ("product", "checks"):
            (self.root / folder).mkdir()
        (self.root / "product/build.txt").write_text("fixture release\n")
        (self.root / "checks/service.py").write_text(CHECKER)
        (self.root / "checks/local.py").write_text(
            '''print('{"cases":[{"id":"c","status":"PASS","observed":"local check passed"}]}')''')
        self.server = HTTPServer(("127.0.0.1", 0), FixtureHandler)
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.server.identity_gate = None
        self.identity = {"service": "fixture", "deployment": DEPLOYMENT,
                         "snapshot": inputs.inventory(self.root, ["product"])}
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.checker = {
            "format": "cases-json", "target_mode": "external-service", "version": "1",
            "argv": [sys.executable, "-I", "-B", "checks/service.py", self.origin],
            "timeout_seconds": 5,
            "service_binding": {"service": "fixture", "deployment": DEPLOYMENT, "probe_timeout_seconds": 3},
        }
        self.config = self.root / "gargli.json"

    def prepare(self, task="sample", *, local=False):
        self.server.requests_seen = []
        self.server.probes = [{"service_identity": self.identity}, {"service_identity": self.identity}]
        self.server.responses = {case: (self.identity, 1) for case in ("a", "b")}
        checkers = {"remote": self.checker}
        items = [item("a", "remote"), item("b", "remote")]
        if local:
            checkers["local"] = {"format": "cases-json", "version": "1", "target_mode": "local-process",
                                 "argv": [sys.executable, "-I", "-B", "checks/local.py"]}
            items.append(item("c", "local"))
        self.config.write_text(json.dumps({
            "task": task, "root": ".", "target": ["product"], "baseline": ["checks"],
            "environment": "isolated loopback", "checkers": checkers}))
        self.tools = ToolSession(self.config)
        checklist = {"request": "Verify the fixture", "include": ["API"], "exclude": [], "items": items}
        registration = self.tools.call("gargli_register", {"checklist": checklist})
        self.submission = {"contract": registration["contract"], "snapshot": registration["snapshot"],
                           "request_id": "submit"}
        self.assertEqual(registration["snapshot"], self.identity["snapshot"])
        self.assertEqual(self.server.requests_seen, [])
        return registration

    def submit(self, **kwargs):
        return self.tools.call("gargli_submit", {**self.submission, **kwargs})

    @staticmethod
    def statuses(run):
        return [row["status"] for row in run["result"]["items"]]


class ExternalServiceTests(ExternalServiceFixture, unittest.TestCase):
    def test_stable_pass_reserved_once_and_offline_readback(self):
        registration = self.prepare()
        budget = registration["time_budget"]
        self.assertEqual((budget["required_calls"], budget["required_seconds"]), (3, 11))
        result = self.submit()
        self.assertEqual(self.statuses(result), ["PASS", "PASS"])
        self.assertEqual(result["result"]["verdict"], "PASSED")
        self.assertEqual((result["calls"], result["seconds"]), (3, 11))
        self.assertEqual(result["time_budget"]["used_seconds"], 11)
        self.assertEqual(result["result"]["service_observation_scope"], "during_run_only")
        audit = result["result"]["receipts"]["remote"]["service_binding"]
        self.assertEqual(audit["expected"], self.identity)
        for phase in ("before", "after"):
            self.assertEqual(audit[phase], {"reason": "VERIFIED", "identity": self.identity})
        for lookup in ({"run_id": result["run_id"]}, {"request_id": "submit"}):
            self.assertEqual(self.tools.call("gargli_status", lookup)["result"], result["result"])
        self.assertEqual(self.submit()["run_id"], result["run_id"])
        self.assertEqual(self.submit(request_id="alias")["run_id"], result["run_id"])
        self.assertEqual(self.server.requests_seen, ["/identity", "/a", "/b", "/identity"])

    def test_stop_hook_reports_run_time_scope_without_probing_again(self):
        self.prepare()
        run = self.submit()
        event = {"hook_event_name": "Stop", "session_id": "fixture", "cwd": str(self.root.resolve()),
                 "turn_id": "one", "stop_hook_active": False}
        message = stop_response(event, self.config, self.submission["contract"])["systemMessage"]
        self.assertIn(run["run_id"], message)
        self.assertIn("recorded deployment", message)
        self.assertEqual(self.server.requests_seen, ["/identity", "/a", "/b", "/identity"])

    def test_stable_product_failure_keeps_its_observation(self):
        self.prepare()
        self.server.responses["b"] = (self.identity, 2)
        result = self.submit()
        self.assertEqual(self.statuses(result), ["PASS", "FAIL"])
        self.assertEqual(result["result"]["verdict"], "CHANGES_REQUIRED")
        self.assertEqual(result["result"]["items"][1]["observed"], "value=2")

    def test_unbound_row_only_loses_its_result(self):
        for index, identity in enumerate((None, dict(self.identity, deployment=OTHER),
                                          dict(self.identity, snapshot=OTHER),
                                          dict(self.identity, service="another"))):
            with self.subTest(identity=identity):
                self.prepare(f"mixed-{index}")
                self.server.responses["b"] = (identity, 987654321)
                result = self.submit()
                self.assertEqual(self.statuses(result), ["PASS", "UNVERIFIED"])
                rejected = result["result"]["items"][1]
                self.assertEqual(rejected["code"], "SERVICE_SNAPSHOT_UNVERIFIED")
                self.assertFalse(rejected["evidence"])
                self.assertNotIn("987654321", json.dumps(rejected))
                self.assertNotEqual(result["result"]["verdict"], "PASSED")
                self.assertEqual(self.server.requests_seen, ["/identity", "/a", "/b", "/identity"])

    def test_bad_pre_probe_prevents_product_check(self):
        invalid = (None, b"not json", b'{"service_identity":{},"service_identity":{}}',
                   b"x" * 8192, {"service_identity": dict(self.identity, snapshot=OTHER)},
                   {"service_identity": dict(self.identity, deployment=OTHER)},
                   {"service_identity": dict(self.identity, service="other")})
        for index, probe in enumerate(invalid):
            with self.subTest(probe=index):
                self.prepare(f"bad-pre-{index}", local=True)
                self.server.probes[0] = probe
                result = self.submit()
                self.assertEqual(self.statuses(result), ["UNVERIFIED", "UNVERIFIED", "PASS"])
                self.assertEqual(self.server.requests_seen, ["/identity"])
                audit = result["result"]["receipts"]["remote"]["service_binding"]
                self.assertIsNone(audit["after"])
                self.assertNotEqual(audit["before"]["reason"], "VERIFIED")
                self.assertEqual(result["result"]["items"][0]["code"], "SERVICE_SNAPSHOT_UNVERIFIED")

    def test_lost_or_changed_post_probe_only_invalidates_this_checker(self):
        for index, probe in enumerate((None, {"service_identity": dict(self.identity, deployment=OTHER)})):
            with self.subTest(probe=index):
                self.prepare(f"bad-post-{index}", local=True)
                self.server.probes[1] = probe
                self.server.responses["b"] = (self.identity, 123456789)
                result = self.submit()
                self.assertEqual(self.server.requests_seen, ["/identity", "/a", "/b", "/identity"])
                self.assertEqual(self.statuses(result), ["UNVERIFIED", "UNVERIFIED", "PASS"])
                for row in result["result"]["items"][:2]:
                    code = "SERVICE_SNAPSHOT_UNVERIFIED" if probe is None else "SERVICE_SNAPSHOT_CHANGED"
                    self.assertEqual(row["code"], code)
                    self.assertFalse(row["evidence"])
                    self.assertNotIn("123456789", json.dumps(row))
                    self.assertNotIn("visual_evidence", row)
                    self.assertNotIn("progress_metrics", row)

    def test_config_without_identity_contract_keeps_zero_remote_calls(self):
        del self.checker["service_binding"]
        self.prepare(local=True)
        result = self.submit()
        self.assertEqual(self.server.requests_seen, [])
        self.assertEqual(self.statuses(result), ["UNVERIFIED", "UNVERIFIED", "PASS"])
        self.assertEqual(result["calls"], 1)

    def test_contract_change_requires_operator_review(self):
        self.prepare()
        config = inputs.load(self.config)
        config["checkers"]["remote"]["service_binding"]["deployment"] = OTHER
        self.config.write_text(json.dumps(config))
        with self.assertRaisesRegex(ValueError, "operator configuration changed"):
            self.submit()
        new = ToolSession(self.config)
        self.assertEqual(new.call("gargli_status", {})["issue"], "CHECKER_CHANGE_REVIEW_REQUIRED")
        self.assertEqual(self.server.requests_seen, [])

    def test_invalid_binding_is_rejected_before_dispatch(self):
        self.prepare()
        good = inputs.load(self.config)
        original = good["checkers"]["remote"]
        binding = original["service_binding"]
        invalid = ({"service_binding": None}, {"target_mode": "local-process"}, {"format": "playwright-json"},
                   {"service_binding": dict(binding, probe_timeout_seconds=True)},
                   {"service_binding": dict(binding, probe_timeout_seconds=31)},
                   {"service_binding": dict(binding, deployment="release-tag")},
                   {"service_binding": dict(binding, deployment=DEPLOYMENT.upper())},
                   {"service_binding": dict(binding, service="a/b")},
                   {"service_binding": dict(binding, snapshot=OTHER)})
        for change in invalid:
            with self.subTest(change=change):
                good["checkers"]["remote"] = {**original, **change}
                self.config.write_text(json.dumps(good))
                with self.assertRaises(ValueError):
                    ToolSession(self.config)
        self.assertEqual(self.server.requests_seen, [])

    def test_pre_probe_cannot_swap_checker_before_product_check(self):
        self.prepare()
        reached, release = Event(), Event()
        self.server.identity_gate = (reached, release)
        with ThreadPoolExecutor(1) as executor:
            first = executor.submit(self.submit)
            try:
                self.assertTrue(reached.wait(5))
                (self.root / "checks/service.py").write_text(CHECKER + "\n# checker changed")
            finally:
                release.set()
            result = first.result(timeout=10)
        self.assertEqual(self.server.requests_seen, ["/identity"])
        self.assertEqual(result["current_verdict"], "BLOCKED")
        self.assertEqual(result["current_issue"], "CHECKER_CHANGE_REVIEW_REQUIRED")
        self.assertEqual(self.statuses(result), ["UNVERIFIED", "UNVERIFIED"])

    def test_unknown_effect_stops_following_phases_and_replay(self):
        # Only the process-settlement boundary is injected. Earlier phases use
        # the real subprocess and loopback service. No request may be retried.
        execute = adapters._execute
        for unknown_at in (1, 2, 3):
            with self.subTest(unknown_at=unknown_at):
                self.prepare(f"unknown-{unknown_at}", local=True)
                calls = []
                def uncertain(spec, root, buffers, *, phase=None):
                    calls.append(phase)
                    if len(calls) == unknown_at:
                        return None, "OUTCOME_UNKNOWN"
                    return execute(spec, root, buffers, phase=phase)

                with patch.object(adapters, "_execute", side_effect=uncertain):
                    result = self.submit()
                    self.assertEqual(result["state"], "OUTCOME_UNKNOWN")
                    self.assertEqual(self.statuses(result), ["UNVERIFIED"] * 3)
                    self.assertEqual(self.submit()["run_id"], result["run_id"])
                self.assertEqual(calls, ["identity", "check", "identity"][:unknown_at])

    def test_concurrent_duplicate_cannot_run_a_second_check(self):
        self.prepare()
        reached, release = Event(), Event()
        self.server.identity_gate = (reached, release)
        with ThreadPoolExecutor(1) as executor:
            first = executor.submit(self.submit)
            try:
                self.assertTrue(reached.wait(5), "initial probe did not reach loopback")
                duplicate = self.submit()
                self.assertEqual(self.server.requests_seen, ["/identity"])
                self.assertEqual(duplicate["state"], "OUTCOME_UNKNOWN")
            finally:
                release.set()
            result = first.result(timeout=10)
        self.assertEqual(duplicate["run_id"], result["run_id"])
        self.assertEqual(self.statuses(result), ["PASS", "PASS"])
        self.assertEqual(self.server.requests_seen, ["/identity", "/a", "/b", "/identity"])

    def enable_environment(self):
        self.identity["environment"] = "dev-1"
        self.checker["service_binding"]["environment"] = "dev-1"

    def test_environment_filters_responses_individually_and_keeps_real_failure(self):
        self.enable_environment()
        for index, (identity, code, fields) in enumerate((
            (None, "SERVICE_SNAPSHOT_UNVERIFIED", None),
            ({key: value for key, value in self.identity.items() if key != "environment"},
             "SERVICE_SNAPSHOT_UNVERIFIED", None),
            (dict(self.identity, credential="private-secret"), "SERVICE_SNAPSHOT_UNVERIFIED", None),
            (dict(self.identity, environment="private-location"), "SERVICE_SNAPSHOT_MISMATCH", ["environment"]),
            (dict(self.identity, service="private-service"), "SERVICE_SNAPSHOT_MISMATCH", ["service"]),
            (dict(self.identity, snapshot=OTHER), "SERVICE_SNAPSHOT_MISMATCH", ["snapshot"]),
            (dict(self.identity, deployment=OTHER), "SERVICE_SNAPSHOT_MISMATCH", ["deployment"]),
        )):
            with self.subTest(index=index):
                self.prepare(f"environment-row-{index}", local=True)
                self.server.responses["a"] = (self.identity, 2)
                self.server.responses["b"] = (identity, 987654321)
                run = self.submit()
                first, second, local = run["result"]["items"]
                self.assertEqual(self.statuses(run), ["FAIL", "UNVERIFIED", "PASS"])
                self.assertEqual(first["service_attribution"], {"reason": "VERIFIED", "identity": self.identity})
                self.assertEqual(second["code"], code)
                self.assertFalse(second["evidence"])
                attribution = second["service_attribution"]
                self.assertEqual(attribution.get("mismatched_fields"), fields)
                self.assertEqual(attribution["reason"], "MISMATCH" if fields else "INVALID_IDENTITY")
                if fields in (["deployment"], ["snapshot"]):
                    self.assertEqual(attribution["identity"], identity)
                else:
                    self.assertIsNone(attribution["identity"])
                self.assertNotIn("service_attribution", local)
                # Include the whole stored result, so joining receipts or feedback cannot leak foreign output.
                stored = json.dumps(run["result"])
                for secret in ("987654321", "private-location", "private-service", "private-secret"):
                    self.assertNotIn(secret, stored)
                self.assertEqual(self.server.requests_seen, ["/identity", "/a", "/b", "/identity"])

    def test_environment_rejects_precheck_mismatch_before_work(self):
        self.enable_environment()
        for index, (probe, code) in enumerate((
            (None, "SERVICE_SNAPSHOT_UNVERIFIED"),
            ({"service_identity": dict(self.identity, environment=["dev-1"])}, "SERVICE_SNAPSHOT_UNVERIFIED"),
            ({"service_identity": dict(self.identity, environment="private-location")}, "SERVICE_SNAPSHOT_MISMATCH"),
            ({"service_identity": dict(self.identity, deployment=OTHER)}, "SERVICE_SNAPSHOT_MISMATCH"),
        )):
            with self.subTest(index=index):
                self.prepare(f"environment-pre-{index}", local=True)
                self.server.probes[0] = probe
                run = self.submit()
                self.assertEqual(self.statuses(run), ["UNVERIFIED", "UNVERIFIED", "PASS"])
                self.assertEqual(run["result"]["items"][0]["code"], code)
                receipt = run["result"]["receipts"]["remote"]
                self.assertEqual(receipt["reason"], code)
                self.assertIsNone(receipt["service_binding"]["after"])
                self.assertNotIn("private-location", json.dumps(run["result"]))
                self.assertEqual(self.server.requests_seen, ["/identity"])

    def test_environment_distinguishes_replacement_from_postcheck_scope_mismatch_and_lost_identity(self):
        self.enable_environment()
        for index, (identity, code) in enumerate((
            (None, "SERVICE_SNAPSHOT_UNVERIFIED"),
            (dict(self.identity, deployment=OTHER, snapshot=OTHER), "SERVICE_SNAPSHOT_CHANGED"),
            (dict(self.identity, deployment=OTHER, environment="private-location"), "SERVICE_SNAPSHOT_MISMATCH"),
            (dict(self.identity, snapshot=OTHER), "SERVICE_SNAPSHOT_MISMATCH"),
        )):
            with self.subTest(index=index):
                self.prepare(f"environment-post-{index}", local=True)
                self.server.responses["b"] = (self.identity, 987654321)
                self.server.probes[1] = {"service_identity": identity} if identity else None
                run = self.submit()
                self.assertEqual(self.statuses(run), ["UNVERIFIED", "UNVERIFIED", "PASS"])
                receipt = run["result"]["receipts"]["remote"]
                self.assertEqual(receipt["reason"], code)
                self.assertEqual(receipt["service_binding"]["before"]["identity"], self.identity)
                for case in run["result"]["items"][:2]:
                    self.assertEqual(case["code"], code)
                    self.assertFalse(case["evidence"])
                self.assertNotIn("987654321", json.dumps(run["result"]))
                self.assertNotIn("private-location", json.dumps(run["result"]))
                self.assertEqual(self.server.requests_seen, ["/identity", "/a", "/b", "/identity"])

    def test_binding_environment_is_an_operator_reviewed_identifier(self):
        self.enable_environment()
        self.prepare()
        config = inputs.load(self.config)
        binding = config["checkers"]["remote"]["service_binding"]
        for field in (None, False, "", "a/b", "a"*129, {"unexpected": "key"}):
            with self.subTest(field=field):
                binding["environment"] = field
                self.config.write_text(json.dumps(config))
                with self.assertRaisesRegex(ValueError, "environment identifier"):
                    ToolSession(self.config)
        binding["environment"] = "prod"
        self.config.write_text(json.dumps(config))
        self.assertEqual(ToolSession(self.config).call("gargli_status", {})["issue"], "CHECKER_CHANGE_REVIEW_REQUIRED")
        self.assertEqual(self.server.requests_seen, [])
