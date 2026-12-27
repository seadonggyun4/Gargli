"""Verify delivery, original-file privacy and native A4 controls with disposable inputs."""
import base64
import json
from pathlib import Path
import socket
import struct
import tempfile
import threading
import unittest
from types import SimpleNamespace

from gargli import design_states, in_app_relay
import test_control_print as print_fixture
import test_deployed_state_scope as scope_fixture


class HostTransport(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        cases = [{"id": c, "state": c, "reference": "private/r.html", "target": "private/t.html",
                  "viewport": {"width": 1280, "height": 800}} for c in ("open", "close", "next")]
        self.request = {"cases": cases, "nonce": "a"*64, "source_root": "SECRET-STAGED-PATH",
                        "contract": "b"*64, "baseline_sha256":"c"*64, "snapshot":"d"*64,
                        "host_challenge":{"request_id":"req","run_id":"run","issued_at_ms":1},
                        "entries":{"private/r.html":"e"*64,"private/t.html":"f"*64},
                        "requirements":[{"id":"PAGE","states":[{"case":c["id"],"kind":"screen"} for c in cases]}],
                        "evidence_root":str(self.root)}

    def test_socket_round_trip_discloses_no_local_file_paths(self):
        q = in_app_relay.public_request(self.request,"PAGE","open")
        self.assertEqual(q["binding"]["host_challenge"], self.request["host_challenge"])
        raw = json.dumps(q)
        for sensitive in (self.request["source_root"], str(self.root), *self.request["entries"]):
            self.assertNotIn(sensitive, raw)
        # Local IPC only. No browser or network service participates.
        with tempfile.TemporaryDirectory(dir="/tmp") as folder, socket.socket(socket.AF_UNIX) as listener:
            path = Path(folder, "h")
            listener.bind(str(path))
            listener.listen(1)
            listener.settimeout(3)
            requests = []
            def serve_one():
                connection, _ = listener.accept()
                with connection, connection.makefile("rb") as f:
                    connection.settimeout(3)
                    size, = struct.unpack(">I", f.read(4))
                    requests.append(json.loads(f.read(size)))
                    connection.sendall(struct.pack(">I",4) + b"null")
            server = threading.Thread(target=serve_one)
            server.start()
            try:
                self.assertIsNone(in_app_relay.socket_exchange(path, timeout=3)(q))
            finally:
                server.join(4)
            self.assertEqual(requests,[q])

    def test_missing_or_invalid_children_cannot_erase_other_packets(self):
        calls = []
        def exchange(challenge):
            binding = challenge["binding"]
            calls.append(binding["case_id"])
            if binding["case_id"]=="close":
                return {"reference":{}, "current":{}}
            if binding["case_id"]=="next":
                raise ConnectionError()
            return {key:{"binding":binding, "side":side} for key, side in
                    (("reference","reference"),("current","target"))}
        rows = in_app_relay.collect(self.request,exchange)["cases"]
        self.assertEqual(calls,["open","close","next"])
        self.assertEqual([r["case"] for r in rows[0]["states"]],["open"])

    def test_refuse_non_socket_or_broad_directory(self):
        path = self.root / "fake"
        path.write_text("")
        with self.assertRaises(ValueError):
            in_app_relay.socket_exchange(path)

    def test_unselected_collector_cannot_create_host_challenge(self):
        self.request.pop("host_challenge")
        with self.assertRaises(ValueError):
            in_app_relay.public_request(self.request,"PAGE","open")


class HostPrintIdentity(unittest.TestCase):
    def setUp(self):
        self.outcome = {"kind":"print_job", "identity_label":"Record ID", "expected_ids":["A","B"]}

    def test_scope_requires_all_retained_cases_and_a4_recipient_policy(self):
        scope = scope_fixture.DeployedStateScope()
        scope.setUp()
        self.addCleanup(scope.doCleanups)
        authority = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(32)
        scope.config["design"]["in_app_host"]={"public_key":"ssh-ed25519 "+base64.b64encode(authority).decode()}
        state = scope.manifest["requirements"][0]["states"][1]
        state.clear()
        state.update(case="open",kind="a4")
        with self.assertRaisesRegex(ValueError,"page identity"):
            scope.scope()
        state["print_identity"] = self.outcome
        self.assertEqual(scope.scope()["requirements"][0]["states"][1]["print_identity"], self.outcome)
        scope.manifest["requirements"][0]["states"].pop()
        with self.assertRaisesRegex(ValueError, "owner for every"):
            scope.scope()

    @unittest.skipUnless(all(design_states._pdf_tool(n) for n in ("pdftotext","pdftoppm","pdfinfo")),
                         "native Poppler required")
    def test_same_pdf_on_both_sides_still_requires_contract_recipient_order(self):
        for recipients, expected in ((["A","B"], "PASS"), (["B","A"], "FAIL")):
            with self.subTest(recipients=recipients):
                original = {"pdf":base64.b64encode(print_fixture.pdf(recipients)).decode()}
                result = design_states._print_result(original, original, {"max_changed_fraction":0},
                            SimpleNamespace(remaining_pixels=64*1024**2), identity=self.outcome)
                self.assertEqual(result["status"],expected)
                self.assertTrue(all(row["changed_fraction"]==0 for row in result["pages"]))
                self.assertEqual("print_record_order" in result["print_identity_errors"]["target"],
                                 expected=="FAIL")
