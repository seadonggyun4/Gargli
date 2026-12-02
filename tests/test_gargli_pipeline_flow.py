"""Exercise the public build CLI, delivery metadata, offline preflight and real stdio MCP."""
from datetime import datetime, timedelta, timezone
import hashlib
from http.server import HTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from zipfile import ZipFile

from test_gargli_external_service import CHECKER, FixtureHandler, item


class DeploymentPipelineFlowTests(unittest.TestCase):
    def cli(self, *args):
        command = [sys.executable, "-m", "gargli", "--config", str(self.config), *map(str, args)]
        return json.loads(subprocess.check_output(command, timeout=15))

    def tool(self, name, arguments):
        messages = [
            {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {},
              "clientInfo": {"name": "pipeline-test", "version": "1"}}},
            {"method": "notifications/initialized"},
            {"id": 2, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
        ]
        wire = "".join(json.dumps({"jsonrpc": "2.0", **message}) + "\n" for message in messages)
        output = subprocess.check_output(
            [sys.executable, "-m", "gargli.mcp", "--config", str(self.config)], input=wire, text=True, timeout=20)
        initialized, reply = map(json.loads, output.splitlines())
        self.assertEqual(initialized["result"]["serverInfo"]["name"], "gargli")
        self.assertEqual(reply["id"], 2)
        self.assertFalse(reply["result"]["isError"], reply)
        return reply["result"]["structuredContent"]

    def test_release_sidecar_offline_preflight_and_attributed_responses(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        project = root / "checkout"
        (project / "product").mkdir(parents=True)
        (project / "checks").mkdir()
        page = project / "product/index.html"
        page.write_text("<title>Isolated delivery</title>", encoding="utf8")
        (project / "checks/remote.py").write_text(CHECKER)
        (project / "checks/local.py").write_text(
            """print('{"cases":[{"id":"c","status":"PASS","observed":"independent local check"}]}')""")
        self.config = root / "gargli.json"
        config = {"task": "pipeline-test", "root": "checkout", "target": ["product"], "baseline": ["checks"],
                  "checkers": {}, "environment": "staging"}
        self.config.write_text(json.dumps(config))
        selection = ["--service", "static-preview", "--environment", "staging"]
        capture_path = root / "build.json"
        captured = self.cli("build-capture", *selection, "--output", capture_path)
        bundle = root / "assets.zip"
        with ZipFile(bundle, "x") as archive:
            archive.write(page, "index.html")
        # Simulate the delivery backend returning the digest of the stored object.
        published = root / "uploaded.zip"
        published.write_bytes(bundle.read_bytes())
        delivered_digest = hashlib.sha256(published.read_bytes()).hexdigest()
        sidecar = root / "deployment.json"
        release = self.cli("deployment-bind", *selection, "--capture", capture_path, "--capture-sha256",
                           captured["capture_sha256"], "--kind", "static-bundle", "--artifact", bundle,
                           "--deployed-digest", "sha256:" + delivered_digest, "--output", sidecar)
        identity = json.loads(sidecar.read_bytes())["service_identity"]
        self.assertEqual(identity, {"service": "static-preview", "environment": "staging",
                                    "deployment": delivered_digest, "snapshot": captured["snapshot"]})
        self.assertEqual(identity, release["service_identity"])
        state_dir = root / ".gargli"
        self.assertFalse(state_dir.exists())

        server = HTTPServer(("127.0.0.1", 0), FixtureHandler)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        server.requests_seen = []
        server.identity_gate = None
        server.probes = [sidecar.read_bytes(), sidecar.read_bytes()]
        server.responses = {"a": (identity, 1), "b": (None, 1)}
        remote = {"format": "cases-json", "target_mode": "external-service", "version": "1", "timeout_seconds": 6,
                  "argv": [sys.executable, "-I", "-B", "checks/remote.py", f"http://127.0.0.1:{server.server_port}"],
                  "service_binding": {"service": "static-preview", "environment": "staging",
                                      "deployment": delivered_digest, "probe_timeout_seconds": 2}}
        local = {"format": "cases-json", "target_mode": "local-process", "version": "1", "timeout_seconds": 4,
                 "argv": [sys.executable, "-I", "-B", "checks/local.py"]}
        config.update(checkers={"remote": remote, "local": local},
                      preflight={"evidence_file": "operator-evidence.json", "requirements": {"a": {}, "b": {}}})
        self.config.write_text(json.dumps(config))
        checklist = {"request": "Verify the new release", "include": ["API"], "exclude": [],
                     "items": [item("a", "remote"), item("b", "remote"), item("c", "local")]}
        registered = self.tool("gargli_register", {"checklist": checklist})
        self.assertEqual(registered["snapshot"], captured["snapshot"])
        state = {p.name: p.read_bytes() for p in state_dir.iterdir() if p.is_file()}
        before = self.tool("gargli_status", {"preflight": True})
        self.assertFalse(before["ready"])
        self.assertEqual([r["id"] for r in before["items"] if not r["ready"]], ["a", "b"])
        clock = datetime.now(timezone.utc)
        observation = {"service_identity": identity}
        evidence = {"version": 1, "task": config["task"], "contract": registered["contract"],
                    "snapshot": captured["snapshot"], "observed_at": clock.isoformat(),
                    "expires_at": (clock + timedelta(minutes=10)).isoformat(), "source_digest": release["identity_sha256"],
                    "items": {"a": observation, "b": observation}}
        (root / config["preflight"]["evidence_file"]).write_text(json.dumps(evidence))
        ready = self.tool("gargli_status", {"preflight": True})
        self.assertTrue(ready["ready"], ready)
        self.assertEqual(ready["observation_scope"], "offline_advisory")
        self.assertEqual({p.name: p.read_bytes() for p in state_dir.iterdir() if p.is_file()}, state)
        self.assertEqual(server.requests_seen, [])

        run = self.tool("gargli_submit", {"contract": registered["contract"], "snapshot": captured["snapshot"],
                                         "request_id": "issued-after-readiness"})
        self.assertEqual((run["calls"], run["seconds"]), (4, 14))
        self.assertEqual([r["status"] for r in run["result"]["items"]], ["PASS", "UNVERIFIED", "PASS"])
        audit = run["result"]["receipts"]["remote"]["service_binding"]
        self.assertEqual(audit["expected"], identity)
        for phase in ("before", "after"):
            self.assertEqual(audit[phase], {"identity": identity, "reason": "VERIFIED"})
        self.assertEqual(self.tool("gargli_status", {"run_id": run["run_id"]})["result"], run["result"])
        self.assertEqual(server.requests_seen, ["/identity", "/a", "/b", "/identity"])
