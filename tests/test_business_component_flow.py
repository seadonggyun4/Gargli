"""Register ordinary, independently deployed business cases through stdio in a temporary project."""
from hashlib import sha256
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

import gargli
from gargli import inputs
from gargli.design_state_service import request_fingerprint


def digest(raw):
    return sha256(raw).hexdigest()


class SignedService(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "X-Fixture-Challenge")
        self.send_header("Access-Control-Allow-Methods", "GET")
        self.end_headers()

    def do_GET(self):
        server = self.server
        mode = server.mode
        identity = server.identity.copy()
        if self.path == "/identity":
            server.probes += 1
            if server.key == "sis" and mode == "rolled" and server.probes == 2:
                identity["instance"] = "a" * 64
            if server.key == "sis" and mode == "missing-before" and server.probes == 1:
                identity = None
            self.reply(json.dumps(identity).encode(), "application/json")
            return
        if server.key == "cms" and self.path in ("/roster", "/menu"):
            action = ("document.body.dataset.ready='yes'" if self.path == "/menu" else
                      f"fetch('{server.origins['sis']}/records?scope={server.query}').then(r=>r.json()).then(r=>"
                      "{document.querySelector('#count').textContent=r.count;document.body.dataset.ready='yes'})"
                      ".catch(()=>{document.body.dataset.ready='request-error'})")
            raw = (f"<!doctype html><link rel='stylesheet' href='{server.origins['static']}/app.css'>"
                   f"<body><button id='action'>Review</button><span id='count'></span><script>{action}</script>").encode()
            kind = "text/html"
        elif server.key == "static" and self.path == "/app.css":
            raw, kind = b"button { display: block }", "text/css"
        elif server.key == "sis" and self.path.startswith("/records?"):
            raw = json.dumps({"count": 0 if mode == "wrong-result" else 1}).encode()
            kind = "application/json"
            if mode == "wrong-instance":
                identity["instance"] = "a" * 64
        else:
            self.send_error(404)
            return
        fields = {"identity":identity,"url":server.origins[server.key]+self.path,"method":"GET","status":200,
                  "body_sha256":digest(raw),"request_body_sha256":digest(b""),"transaction":secrets.token_hex(16),
                  "challenge": self.headers.get("X-Fixture-Challenge")}
        signed = json.dumps(fields, separators=(",",":"))
        self.reply(raw, kind, None if mode == "missing-receipt" and server.key=="sis" else signed)

    def reply(self, raw, kind, signed=None):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        if signed:
            self.send_header("X-Fixture-Receipt", signed)
            sig = hmac.digest(("synthetic-"+self.server.key).encode(), signed.encode(), "sha256").hex()
            self.send_header("X-Fixture-Signature", sig)
        self.end_headers()
        self.wfile.write(raw)


class StdioTools:
    def tool(self, name, args):
        lines = [{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25",
                  "capabilities":{},"clientInfo":{"name":"fixture","version":"1"}}},
                 {"jsonrpc":"2.0","method":"notifications/initialized"},
                 {"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":name,"arguments":args}}]
        package = Path(self.pkg)
        installed = (package/"gargli").is_relative_to(Path(sys.prefix).resolve())
        cmd = [sys.executable, *(["-I"] if installed else []), "-B", "-m","gargli.mcp","--config",str(self.config)]
        result = subprocess.run(cmd,cwd=self.root if installed else package,
                                input="".join(json.dumps(i)+"\n" for i in lines),text=True,
                                capture_output=True,check=True,timeout=95)
        init, answer = [json.loads(line)["result"] for line in result.stdout.splitlines()]
        self.assertEqual(init["serverInfo"]["version"],gargli.__version__)
        self.assertFalse(answer["isError"], answer)
        return answer["structuredContent"]


@unittest.skipUnless(importlib.util.find_spec("playwright"), "requires the Chromium extra")
class OrdinaryBusinessFlow(StdioTools, unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for folder in ("checks", "product"):
            (self.root/folder).mkdir()
        (self.root/"product/build.txt").write_text("Independent static module content")
        shutil.copyfile(Path(__file__).parent/"fixtures/business_component_checker.py",
                        self.root/"checks/check.py")
        self.services = {}
        for key in ("cms", "static", "sis"):
            server = ThreadingHTTPServer(("127.0.0.1", 0), SignedService)
            self.addCleanup(server.server_close)
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval":.02}, daemon=True)
            thread.start()
            self.addCleanup(thread.join)
            self.addCleanup(server.shutdown)
            self.services[key] = server
        origins = {k:f"http://127.0.0.1:{s.server_port}" for k,s in self.services.items()}
        (self.root/"checks/origins.json").write_text(json.dumps(origins))
        members = {}
        for key, server in self.services.items():
            identity = {"service":key,"environment":"dev","snapshot":inputs.inventory(self.root,["product"])
                        if key == "static" else digest(key.encode()),"deployment":digest((key+"-release").encode())}
            if key == "sis":
                identity.update(deployment_kind="docker-compose-image-config",instance="b"*64)
            members[key] = server.identity = identity
            server.key, server.origins = key, origins
        definitions = {"menu-doc":("cms","/menu","document"),"roster-doc":("cms","/roster","document"),
                       "module":("static","/app.css","stylesheet"),"records":("sis","/records","fetch")}
        routes = {k:{"member":m,"origin":origins[m],"path":p,"resource_types":[t]}
                  for k,(m,p,t) in definitions.items()}
        required = {"menu":["menu-doc","module"],"roster":["roster-doc","module","records"]}
        requests = {case:{k:[request_fingerprint("GET", routes[k]["origin"]+routes[k]["path"]+
                            ("?scope=town" if k=="records" else ""))] for k in keys}
                    for case,keys in required.items()}
        self.pkg = str(Path(gargli.__file__).resolve().parent.parent)
        spec = {"format":"cases-json","version":"1","target_mode":"external-service","timeout_seconds":45,
                "argv":[sys.executable,"-I","-B","checks/check.py",self.pkg,"checks/origins.json"],
                "service_binding":{"environment":"dev","probe_timeout_seconds":3,"component_set":{
                    "purpose":"business-cases-v1","target_snapshot":members["static"]["snapshot"],"members":members,
                    "routes":routes,"required_routes":required,"required_requests":requests,
                    "required_items":{"roster":"T-ROSTER","menu":"T-MENU"}}}}
        self.config = self.root/"gargli.json"
        self.config.write_text(json.dumps({"task":"business-component-fixture","root":".","target":["product"],
                                           "baseline":["checks"],"environment":"dev","checkers":{"ordinary":spec}}))
        self.checklist={"request":"Check the two business outcomes","include":["business flow"],"exclude":[],
                        "items":[{"id":"T-"+case.upper(),"checker":"ordinary","case":case,"expectation":"Expected action",
                                  "basis":"reviewed synthetic workflow","evidence_requirements":["case_result"]}
                                 for case in required]}
        for server in self.services.values():
            server.probes = 0

    def run_example(self, mode):
        for server in self.services.values():
            server.mode = mode
            server.query = "another-town" if mode=="wrong-query" else "town"
        registration=self.tool("gargli_register",{"checklist":self.checklist})
        self.assertEqual(registration["items"],2)
        self.assertTrue(all(s.probes==0 for s in self.services.values()))
        args={"contract":registration["contract"],"snapshot":registration["snapshot"],"request_id":"probe-"+mode}
        run=self.tool("gargli_submit",args)
        rows={r["id"]:r for r in run["result"]["items"]}
        self.assertEqual(set(rows),{"T-ROSTER","T-MENU"})
        self.assertEqual(rows["T-MENU"]["status"],"PASS",rows)
        self.assertEqual(set(rows["T-MENU"]["business_attribution"]["members"]), {"cms", "static"})
        if mode in {"valid", "wrong-result"}:
            attribution = rows["T-ROSTER"]["business_attribution"]
            self.assertEqual(set(attribution["members"]), {"cms", "static", "sis"})
            self.assertEqual(attribution["response_count"], 3)
            self.assertEqual(len({r["receipt_sha256"] for r in attribution["responses"]}), 3)
        reread=self.tool("gargli_status",{"request_id":args["request_id"]})
        self.assertEqual(run["run_id"],reread["run_id"])
        self.assertEqual(run["result"],reread["result"])
        self.assertTrue(all(s.probes==2 for s in self.services.values()))
        return run, rows["T-ROSTER"]

    def test_all_three_deployments_prove_one_existing_requirement(self):
        run, result=self.run_example("valid")
        self.assertEqual((run["current_verdict"],result["status"]),("PASSED","PASS"),result)

    def test_authentic_wrong_business_result_is_a_failure(self):
        run, result=self.run_example("wrong-result")
        self.assertEqual((run["current_verdict"],result["status"]),("CHANGES_REQUIRED","FAIL"),result)

    def assert_roster_unverified(self, mode):
        run, result = self.run_example(mode)
        self.assertEqual((run["current_verdict"], result["status"]), ("UNVERIFIED", "UNVERIFIED"), result)
        return result

    def test_sis_receipt_missing(self):
        self.assert_roster_unverified("missing-receipt")

    def test_other_sis_instance(self):
        self.assert_roster_unverified("wrong-instance")

    def test_other_jurisdiction_request(self):
        self.assert_roster_unverified("wrong-query")

    def test_sis_replaced_before_final_probe(self):
        result = self.assert_roster_unverified("rolled")
        self.assertEqual(result["code"], "BUSINESS_COMPONENT_AFTER_UNVERIFIED")

    def test_unobserved_sis_before_check_preserves_independent_menu(self):
        result = self.assert_roster_unverified("missing-before")
        self.assertEqual(result["code"], "BUSINESS_COMPONENT_BEFORE_UNVERIFIED")
