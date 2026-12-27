"""Real Chromium on a disposable HTTP component set. No external account or product data."""
import copy
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
from threading import Thread
import unittest
from gargli import inputs, design_components
from test_gargli_external_design import HTML, DesignProject

def h(data):
    return sha256(data).hexdigest()

CHECKER = '''from pathlib import Path
import hashlib, json, sys, os
from urllib.request import urlopen
origin = sys.argv[2]
if os.environ["GARGLI_SERVICE_PHASE"] == "identity":
    print(urlopen(origin + "/identity", timeout=2).read().decode())
else:
    sys.path.insert(0,sys.argv[1])
    from gargli.design_live import capture_case
    from playwright.sync_api import sync_playwright
    req=json.loads(Path(os.environ["GARGLI_DESIGN_REQUEST"]).read_bytes())
    digest=lambda b:hashlib.sha256(b).hexdigest()
    def actual(response):
        # Isolated loopback only. In production a reviewed checker must authenticate
        # the producer of each component receipt and verify it against the response.
        document=response.headers.get("x-test-receipt")
        if not document: raise ValueError("Missing component receipt.")
        obj=json.loads(document)
        if obj["uri"] != digest(response.url.encode()) or obj["status"] != response.status:
            raise ValueError("Receipt did not cover this response.")
        return {"service_identity":obj["identity"], "body_sha256":obj["body_sha256"],
                "receipt_sha256":digest(document.encode())}
    def open_case(page,case):
        doc=page.goto(origin + "/record")
        if sys.argv[3] != "omit-fetch":
            page.evaluate("() => fetch('/business').then(r=>r.json())")
        return doc
    with sync_playwright() as pw:
        browser=pw.chromium.launch()
        result=[]
        for case in req["cases"]:
            ctx=browser.new_context(viewport=case["viewport"],device_scale_factor=1, reduced_motion="reduce",
                color_scheme="light", service_workers="block", timezone_id="UTC")
            try:
                row=capture_case(req,case["id"],ctx.new_page(),open_case=open_case,identity_from_response=actual)
            except ValueError:
                row={"id":case["id"],"status":"UNVERIFIED","observed":"Unable to attribute a live case."}
            result.append(row)
            ctx.close()
        browser.close()
    print(json.dumps({"cases":result}))
'''

class LiveComponents(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        st=self.server
        st.visited.append(self.path)
        if self.path == "/identity":
            names = dict(st.members)
            if st.mode == "missing-before":
                del names["cms"]
            if st.mode == "restart-after" and st.visited.count("/identity")==2:
                names["api"]=dict(names["api"],instance="f"*64)
            body, kind = json.dumps({"component_identities":names}).encode(),"application/json"
            proof = None
        else:
            entry={"/record":("cms",(HTML + '<link rel="stylesheet" href="/screen.css">').encode(),"text/html"),
                   "/screen.css":("front",b'/* matches local reference */',"text/css"),
                   "/business":("api",b'{"count":1}',"application/json")}.get(self.path)
            if entry is None:
                self.send_error(404)
                return
            name, body, kind=entry
            if st.mode == "pixel-change" and self.path == "/screen.css":
                body=b"body{background:red}"
            member=st.members[name]
            if self.path == "/business" and st.mode=="wrong-member": member=st.members["front"]
            if self.path == "/business" and st.mode=="wrong-instance": member=dict(member,instance="d"*64)
            body_hash="f"*64 if self.path=="/business" and st.mode=="changed-bytes" else h(body)
            proof=json.dumps({"uri":h((st.origin+self.path).encode()),"status":200,"identity":member,"body_sha256":body_hash})
            if self.path=="/record" and st.mode=="no-cms-receipt":
                proof=None
        self.send_response(200)
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Content-Type",kind)
        if proof:
            st.served_receipts[self.path] = json.loads(proof)
            self.send_header("X-Test-Receipt", proof)
        self.end_headers()
        self.wfile.write(body)

class ComponentBrowser(DesignProject, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.server=HTTPServer(("127.0.0.1",0),LiveComponents)
        self.addCleanup(self.server.server_close)
        thread=Thread(target=self.server.serve_forever,kwargs={"poll_interval":0.025}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.origin=f"http://127.0.0.1:{self.server.server_port}"
        self.server.origin=self.origin
        self.server.visited=[]
        self.server.served_receipts = {}
        self.server.mode="pass"
        target=inputs.inventory(self.root,self.config["target"])
        members={k:dict(service=k, environment="dev", deployment=h(k.encode()), snapshot=h((k+"-source").encode()))
                 for k in ("cms","front","api")}
        members["front"]["snapshot"]=target
        members["api"].update(deployment_kind="docker-compose-image-config",instance="a"*64)
        self.server.members=copy.deepcopy(members)
        routes={key:dict(origin=self.origin,path=path,resource_types=[kind],member=member) for key,path,kind,member in
                [("page","/record","document","cms"),("style","/screen.css","stylesheet","front"),("data","/business","fetch","api")]}
        self.definition = dict(target_snapshot=target,members=members,routes=routes,required_routes={"one":list(routes)})
        self.checker["service_binding"]={"component_set":self.definition,"probe_timeout_seconds":3,"environment":"dev"}
        (self.root/"checks/check.py").write_text(CHECKER)
        self.checker["argv"].extend([str(Path(__file__).resolve().parents[1]),self.origin,"pass"])

    def exercise(self, mode):
        self.server.mode=mode
        self.checker["argv"][-1]=mode
        self.register()
        run=self.submit()
        self.assertEqual(len(run["result"]["items"]),1,run.get("issue"))
        item,=run["result"]["items"]
        self.assertEqual(item["id"],"design:one")
        return item,run["result"]["receipts"]["live"]["service_binding"]

    def test_distinct_witnesses_survive_as_one_item(self):
        item,audit=self.exercise("pass")
        self.assertEqual(item["status"],"PASS",item)
        observed=item["external_design"]["response_evidence"]
        self.assertEqual({(r["route"],r["member"]) for r in observed},{("page","cms"),("style","front"),("data","api")})
        self.assertTrue(all(r["service_identity"] == self.server.members[r["member"]] for r in observed))
        for stage in ("before","after"):
            self.assertEqual(audit[stage]["reason"],"VERIFIED")
            self.assertEqual(set(audit[stage]["members"]),set(self.server.members))

    def test_pixel_fail_with_verified_components(self):
        item,_=self.exercise("pixel-change")
        self.assertEqual(item["status"],"FAIL",item)

    def test_missing_mandatory_response(self):
        self.assertEqual(self.exercise("omit-fetch")[0]["status"],"UNVERIFIED")

    def test_wrong_member(self):
        self.assertEqual(self.exercise("wrong-member")[0]["status"],"UNVERIFIED")

    def test_wrong_instance(self):
        self.assertEqual(self.exercise("wrong-instance")[0]["status"],"UNVERIFIED")

    def test_wrong_bytes(self):
        self.assertEqual(self.exercise("changed-bytes")[0]["status"],"UNVERIFIED")

    def test_unknown_cms_source_even_with_static_and_api_attested(self):
        row, audit = self.exercise("no-cms-receipt")
        self.assertEqual(row["status"], "UNVERIFIED")
        self.assertNotIn("external_design", row)
        receipts = self.server.served_receipts
        self.assertNotIn("/record", receipts)
        self.assertEqual(receipts["/screen.css"]["identity"], self.server.members["front"])
        self.assertEqual(receipts["/business"]["identity"], self.server.members["api"])
        for phase in ("before", "after"):
            observed = audit[phase]["members"]
            for name, expected in self.server.members.items():
                self.assertEqual(observed[name], {"reason": "VERIFIED", "identity": expected})

    def test_restart_after_even_if_product_matches(self):
        row,audit=self.exercise("restart-after")
        self.assertEqual((row["status"],row["code"]),("UNVERIFIED","SERVICE_SNAPSHOT_INSTANCE_CHANGED"))
        self.assertEqual(audit["after"]["members"]["api"]["reason"],"MISMATCH")

    def test_missing_probe_prevents_execution(self):
        row,audit=self.exercise("missing-before")
        self.assertEqual(row["status"],"UNVERIFIED")
        self.assertEqual(self.server.visited,["/identity"])
        self.assertIsNone(audit["after"])

    def test_ambiguous_routing_rejected(self):
        self.definition["routes"]["also"]=dict(self.definition["routes"]["page"])
        with self.assertRaisesRegex(ValueError,"unambiguous"):
            self.register()

    def test_unbound_inventory_not_accepted(self):
        self.definition["target_snapshot"]="0"*64
        with self.assertRaisesRegex(ValueError,"inventory"):
            self.register()
