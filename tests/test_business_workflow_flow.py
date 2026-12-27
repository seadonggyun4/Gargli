"""One official requirement spanning repeated requests and two authenticated sessions."""
from hashlib import sha256
import hmac
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import secrets
import shutil
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

import gargli
from gargli import inputs
from gargli.design_state_service import request_fingerprint
from test_business_component_flow import StdioTools


def digest(data):
    return sha256(data).hexdigest()


class WorkflowIssuer(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, body, mime, proof=None):
        self.send_response(200)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", self.server.origins["cms"])
        self.send_header("Access-Control-Allow-Credentials", "true")
        if proof:
            signed = json.dumps(proof, separators=(",", ":"), sort_keys=True)
            self.send_header("X-Test-Receipt", signed)
            self.send_header("X-Test-Signature", hmac.digest(self.server.key.encode(), signed.encode(), "sha256").hex())
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", self.server.origins["cms"])
        self.send_header("Access-Control-Allow-Credentials", "true")
        self.send_header("Access-Control-Allow-Headers", "X-Test-Challenge")
        self.end_headers()

    def do_GET(self):
        from gargli.business_workflow import actor_fingerprint

        server = self.server
        if self.path == "/identity":
            server.probes += 1
            self.reply(json.dumps(server.identity).encode(), "application/json")
            return
        cookies = SimpleCookie(self.headers.get("Cookie", ""))
        token = cookies["fixture_session"].value if "fixture_session" in cookies else None
        if token not in server.sessions:
            self.send_error(403)
            return
        actor, jurisdiction = server.sessions[token]
        challenge = self.headers.get("X-Test-Challenge")
        if server.member == "cms" and self.path == "/view":
            endpoint = server.origins["records"] + "/records?filter="
            body = ("""<!doctype html><button onclick="loadList('all')">All</button>
            <button onclick="loadList('part')">Filtered</button><output></output>
            <script>async function loadList(mode) {
               const out = document.querySelector('output'); out.dataset.ready='no';
               try {const r = await fetch(ENDPOINT + mode, {credentials:'include'});
                    out.textContent = JSON.stringify(await r.json());}
               catch(e) {out.textContent='[]';} out.dataset.ready='yes';
            }</script>""".replace("ENDPOINT", json.dumps(endpoint))).encode()
            mime = "text/html"
        elif server.member == "records" and self.path in ("/records?filter=all", "/records?filter=part"):
            server.requests.append((token, self.path, challenge))
            ids = ["A-01", "A-02"] if actor == "clerk" else ["B-03"]
            if self.path.endswith("=part"):
                ids = ids[:1]
            if server.mode == "wrong-restored-order" and actor == "clerk" and len(server.requests) == 3:
                ids.reverse()
            if server.mode == "wrong-applicant" and actor == "reviewer":
                ids = ["A-01"]
            if server.mode == "wrong-jurisdiction" and actor == "reviewer":
                jurisdiction = "north"
            body, mime = json.dumps(ids).encode(), "application/json"
        else:
            self.send_error(404)
            return
        proof = {"challenge": challenge, "url": server.origins[server.member] + self.path,
                 "method": "GET", "status": 200, "body": digest(body), "request_body": digest(b""),
                 "identity": server.identity, "transaction": secrets.token_hex(16),
                 "session": digest(token.encode()), "actor": actor_fingerprint(actor, jurisdiction)}
        if server.mode == "old-transaction" and server.member == "records":
            if len(server.requests) == 1:
                server.first_proof = proof.copy()
            if len(server.requests) == 3:
                proof = server.first_proof
        self.reply(body, mime, proof)


@unittest.skipUnless(importlib.util.find_spec("playwright"), "requires the Chromium extra")
class WorkflowStdio(StdioTools, unittest.TestCase):
    def setUp(self):
        from gargli.business_workflow import actor_fingerprint, value_fingerprint

        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.pkg = str(Path(gargli.__file__).resolve().parent.parent)
        (self.root / "checks").mkdir()
        (self.root / "target").write_text("fixture CMS build")
        shutil.copyfile(Path(__file__).parent / "fixtures/business_workflow_checker.py", self.root / "checks/runner.py")
        self.servers = {}
        for member in ("cms", "records"):
            srv = ThreadingHTTPServer(("127.0.0.1", 0), WorkflowIssuer)
            thread = Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            thread.start()
            self.addCleanup(srv.server_close)
            self.addCleanup(thread.join)
            self.addCleanup(srv.shutdown)
            self.servers[member] = srv

        origins = {name: f"http://127.0.0.1:{srv.server_port}" for name, srv in self.servers.items()}
        keys = {name: secrets.token_hex(24) for name in origins}
        accounts = {"clerk-session": secrets.token_hex(24), "reviewer-session": secrets.token_hex(24)}
        sessions = {accounts["clerk-session"]: ("clerk", "north"),
                    accounts["reviewer-session"]: ("reviewer", "south")}
        snapshot = inputs.inventory(self.root, ["target"])
        members = {}
        for member, server in self.servers.items():
            server.member, server.origins, server.key = member, origins, keys[member]
            server.probes, server.requests, server.sessions, server.mode = 0, [], sessions, "valid"
            members[member] = server.identity = {"service": member, "environment": "dev",
                "deployment": digest((member + "-release").encode()),
                "snapshot": snapshot if member == "cms" else digest(b"independent service source")}
        (self.root / "checks/fixture.json").write_text(json.dumps({"keys": keys, "origins": origins, "accounts": accounts}))
        doc = request_fingerprint("GET", origins["cms"] + "/view")
        all_rows = request_fingerprint("GET", origins["records"] + "/records?filter=all")
        part = request_fingerprint("GET", origins["records"] + "/records?filter=part")
        steps = []
        for name, role, session, requests, expected in (
            ("initial", ("clerk", "north"), "clerk-session", {"page":[doc], "list":[all_rows]}, ["A-01","A-02"]),
            ("filter", ("clerk", "north"), "clerk-session", {"list":[part]}, ["A-01"]),
            ("restore", ("clerk", "north"), "clerk-session", {"list":[all_rows]}, ["A-01","A-02"]),
            ("second-session", ("reviewer", "south"), "reviewer-session", {"page":[doc], "list":[all_rows]}, ["B-03"]),
        ):
            steps.append({"id": name, "session": session, "actor_sha256": actor_fingerprint(*role),
                          "identity_route":"list", "requests":requests, "fields":["roster"],
                          "expected":{"roster":value_fingerprint(expected)}})
        comparisons = [{"left":["initial","roster"], "right":[right,"roster"], "op":op}
                       for right, op in (("restore", "same"), ("filter", "different"), ("second-session","different"))]
        definition = {"purpose":"business-cases-v2", "target_snapshot":snapshot, "members":members,
                      "routes":{"page":{"member":"cms","origin":origins["cms"],"path":"/view","resource_types":["document"]},
                                "list":{"member":"records","origin":origins["records"],"path":"/records","resource_types":["fetch"]}},
                      "required_routes":{"roster":["page","list"]},
                      "required_requests":{"roster":{"page":[doc],"list":[all_rows,part]}},
                      "required_items":{"roster":"T-ROSTER"},
                      "workflows":{"roster":{"steps":steps, "comparisons":comparisons}}}
        checker = {"format":"cases-json","target_mode":"external-service","version":"1","timeout_seconds":45,
                   "argv":[sys.executable,"-I","-B","checks/runner.py",self.pkg,"checks/fixture.json"],
                   "service_binding":{"environment":"dev","probe_timeout_seconds":3,"component_set":definition}}
        self.config = self.root / "gargli.json"
        self.config.write_text(json.dumps({"task":"role-roster","root":".","target":["target"],"baseline":["checks"],
                                           "environment":"dev","checkers":{"roster-check":checker}}))
        self.checklist = {"request":"Confirm the scoped roster and the restored list", "include":["workflow"],"exclude":[],
                          "items":[{"id":"T-ROSTER","checker":"roster-check","case":"roster",
                                    "expectation":"Restore the clerk's ordered list; show the other authorized list to the reviewer",
                                    "basis":"independent role fixture","evidence_requirements":["case_result"]}]}

    def submit(self, mode="valid"):
        for s in self.servers.values():
            s.mode = mode
        registered = self.tool("gargli_register", {"checklist": self.checklist})
        self.assertEqual(registered["items"], 1)
        self.assertTrue(all(s.probes == 0 for s in self.servers.values()))
        request_id = "workflow-" + mode
        result = self.tool("gargli_submit", {"contract": registered["contract"], "snapshot": registered["snapshot"],
                                           "request_id": request_id})
        self.assertEqual(result["result"], self.tool("gargli_status", {"request_id": request_id})["result"])
        self.assertTrue(all(s.probes == 2 for s in self.servers.values()))
        item, = result["result"]["items"]
        self.assertEqual(item["id"], "T-ROSTER")
        return item, result

    def test_fresh_restore_and_independently_authenticated_second_role(self):
        item, result = self.submit()
        self.assertEqual((item["status"], result["current_verdict"]), ("PASS", "PASSED"), item)
        observations = self.servers["records"].requests
        self.assertEqual([path for _, path, _ in observations], ["/records?filter=all", "/records?filter=part",
                                                                  "/records?filter=all", "/records?filter=all"])
        self.assertEqual(len({entry[2] for entry in observations}), 4)
        self.assertEqual(len({entry[0] for entry in observations}), 2)

    def test_attributable_wrong_applicant(self):
        item, _ = self.submit("wrong-applicant")
        self.assertEqual(item["status"], "FAIL", item)

    def test_attributable_incorrect_restored_order(self):
        item, _ = self.submit("wrong-restored-order")
        self.assertEqual(item["status"], "FAIL", item)

    def test_wrong_jurisdiction_loses_attribution(self):
        item, _ = self.submit("wrong-jurisdiction")
        self.assertEqual(item["status"], "UNVERIFIED", item)

    def test_old_response_cannot_prove_restore(self):
        item, _ = self.submit("old-transaction")
        self.assertEqual(item["status"], "UNVERIFIED", item)
