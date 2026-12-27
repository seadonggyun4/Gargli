"""Business-state collection against three independent signed loopback services."""
from contextlib import contextmanager
from hashlib import sha256
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from threading import Thread
from unittest import TestCase, skipUnless
from unittest.mock import patch
from urllib.parse import urlsplit

from gargli import business_live, design_components


def digest(raw):
    return sha256(raw).hexdigest()


class SignedCase(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "X-Fixture-Challenge")
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("content-length", "0"))
        self.server.received_posts.append((self.path, self.rfile.read(length)))
        self.do_GET()

    def do_GET(self):
        site = self.server
        if site.role == "cms":
            body = (f'<output>loading</output><script src="{site.origins["module"]}/app.js"></script>').encode()
            mime = "text/html"
        elif site.role == "module":
            role = "other" if site.mode == "wrong-request" else "clerk"
            endpoint = site.origins["sis"] + "/result?role=" + role
            options = {}
            if site.mode.startswith("post-"):
                options = {"method":"POST","body":"reviewed" if site.mode!="post-wrong-body" else "other"}
                if site.mode=="post-unselected":
                    endpoint = site.origins["sis"] + "/sibling-work"
            body = (f"fetch({json.dumps(endpoint)},{json.dumps(options)}).then(r=>r.json()).then(data=>"
                    "document.querySelector('output').textContent=data.outcome).catch(()=>"
                    "document.querySelector('output').textContent='blocked')").encode()
            mime = "text/javascript"
        else:
            body = json.dumps({"outcome": "incorrect" if site.mode == "business-defect" else "correct"}).encode()
            mime = "application/json"
        site.counter += 1
        actual = dict(site.identity)
        if site.mode == "wrong-instance":
            actual["instance"] = "e" * 64
        proof = {"identity": actual, "body_sha256": digest(body), "url": site.origins[site.role] + self.path,
                 "method": self.command, "sequence": site.counter, "challenge": self.headers.get("X-Fixture-Challenge")}
        if site.mode == "replayed":
            proof["challenge"] = "b" * 64
        if site.mode == "body-tampering":
            proof["body_sha256"] = "f" * 64
        payload = json.dumps(proof, sort_keys=True, separators=(",", ":"))
        signature = hmac.digest(site.signing_key, payload.encode(), "sha256").hex()
        if site.mode == "unsigned":
            signature = "1" * 64
        self.send_response(403 if site.mode == "denied" else 200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("X-Fixture-Receipt", payload)
        self.send_header("X-Fixture-Signature", signature)
        self.end_headers()
        self.wfile.write(body)


@skipUnless(importlib.util.find_spec("playwright"), "requires the Chromium extra")
class BusinessPage(TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.sites = {}
        self.routes = {}
        for role in ("cms", "module", "sis"):
            srv = ThreadingHTTPServer(("127.0.0.1", 0), SignedCase)
            self.addCleanup(srv.server_close)
            self.sites[role] = srv
            srv.role = role
            srv.signing_key = ("fixture-key-" + role).encode()
            srv.identity = {"service":role, "environment":"dev", "snapshot":digest(role.encode()),
                            "deployment":digest((role+"build").encode()),
                            "deployment_kind":"docker-compose-image-config","instance":digest((role+"instance").encode())}
            srv.counter = 0
            srv.received_posts = []
            srv.mode = ""
        origins = {role:f"http://127.0.0.1:{s.server_port}" for role,s in self.sites.items()}
        for role, path, kind in [("cms","/start","document"), ("module","/app.js","script"), ("sis","/result","fetch")]:
            s = self.sites[role]
            s.origins = origins
            thread = Thread(target=s.serve_forever, kwargs={"poll_interval":0.01}, daemon=True)
            thread.start()
            self.addCleanup(thread.join)
            self.addCleanup(s.shutdown)
            self.routes[role] = {"origin":origins[role], "path":path, "resource_types":[kind], "member":role}
        self.challenge = "3" * 64
        self.req = {"schema":"gargli-business-v1", "cases":{"grant":self.challenge},
                    "routes":self.routes, "required_routes":{"grant":list(self.routes)}}
        from gargli.design_state_service import request_fingerprint
        self.req["required_requests"] = {"grant":{name:[request_fingerprint("GET",route["origin"]+route["path"]
                                            + ("?role=clerk" if name=="sis" else ""))]
                                         for name,route in self.routes.items()}}
        self.definition = {"members":{role:s.identity for role,s in self.sites.items()},
                           "routes":self.routes, "required_routes":self.req["required_routes"]}

    @contextmanager
    def page(self):
        # This fixture contains only three disposable local services. Their
        # handlers sign the fresh request challenge with per-service test keys.
        ctx = self.browser.new_context(service_workers="block", extra_http_headers={"X-Fixture-Challenge":self.challenge})
        try:
            yield ctx.new_page()
        finally:
            ctx.close()

    def open(self, page, case):
        self.assertEqual(case, "grant")
        response = page.goto(self.routes["cms"]["origin"] + "/start")
        page.wait_for_function("document.querySelector('output').textContent !== 'loading'", timeout=5000)
        return response

    def verifier(self, response, challenge):
        role = next(role for role,s in self.sites.items() if s.server_port == urlsplit(response.url).port)
        raw = response.headers["x-fixture-receipt"]
        sig = hmac.digest(self.sites[role].signing_key, raw.encode(), "sha256").hex()
        if not hmac.compare_digest(sig, response.headers["x-fixture-signature"]):
            raise ValueError("Synthetic signature invalid")
        proof = json.loads(raw)
        if proof["url"] != response.url or proof["method"] != response.request.method or proof["challenge"] != challenge:
            raise ValueError("Synthetic transaction mismatch")
        return {"service_identity":proof["identity"], "receipt_sha256":digest(raw.encode()),
                "body_sha256":proof["body_sha256"], "challenge":proof["challenge"]}

    @staticmethod
    def observe(page):
        result = page.locator("output").text_content()
        return {"status":"PASS" if result == "correct" else "FAIL", "observed":"BUSINESS_OUTCOME"}

    def collect(self, page, **kw):
        return business_live.capture(self.req, "grant", page,
                  open_state=kw.get("open_state",self.open), observe=kw.get("observe",self.observe),
                  verify_response=kw.get("verify_response",self.verifier))

    def test_three_real_origins_and_business_defect_are_measured(self):
        from gargli import business_evidence
        for mode, status in [("", "PASS"), ("business-defect","FAIL")]:
            self.sites["sis"].mode = mode
            with self.subTest(mode=mode), self.page() as p, patch.object(business_evidence,"record") as publish:
                self.collect(p)
                row = publish.call_args.kwargs
                self.assertEqual(row["status"], status)
                evidence = row["responses"]
                self.assertEqual({r["member"] for r in evidence}, {"cms","module","sis"})
                self.assertEqual(len({r["receipt_sha256"] for r in evidence}), 3)
                self.assertTrue(all(r["challenge"] == self.challenge for r in evidence))
                self.assertEqual(row["document_url_sha256"], digest((self.routes["cms"]["origin"]+"/start").encode()))
                self.assertNotIn("role=clerk", json.dumps(evidence))
                self.assertNotIn("127.0.0.1", json.dumps(evidence))

    def test_misattributed_or_opaque_responses_cannot_attest_a_verdict(self):
        from gargli import business_evidence
        for mode in ("replayed","body-tampering","unsigned","denied"):
            self.sites["sis"].mode = mode
            with self.subTest(mode=mode), self.page() as p, patch.object(business_evidence,"record") as publish:
                with self.assertRaises(ValueError):
                    self.collect(p)
                publish.assert_not_called()

    def test_http_writes_require_the_exact_current_case_before_the_server_receives_them(self):
        from gargli import business_evidence
        from gargli.design_state_service import request_fingerprint

        sis = self.sites["sis"]
        actual_path = "/result?role=clerk"
        self.req["required_requests"]["grant"]["sis"] = [
            request_fingerprint("POST",sis.origins["sis"]+actual_path,b"reviewed")]
        # This other route belongs to a different case in the same checker batch.
        self.req["routes"]["sibling-only"] = {**self.routes["sis"], "path":"/sibling-work"}
        for mode in ("post-wrong-body","post-unselected","", "post-correct"):
            with self.subTest(mode=mode), self.page() as page, patch.object(business_evidence,"record") as record:
                self.sites["module"].mode = mode
                if mode=="post-correct":
                    self.collect(page)
                    self.assertEqual(record.call_args.kwargs["status"], "PASS")
                    self.assertEqual(sis.received_posts, [(actual_path,b"reviewed")])
                    self.assertEqual(sis.counter, 1)
                else:
                    with self.assertRaises(ValueError):
                        self.collect(page)
                    record.assert_not_called()
                    self.assertEqual(sis.received_posts, [])
                    self.assertEqual(sis.counter, 0)

    def test_legitimately_signed_wrong_instance_cannot_satisfy_expected_vector(self):
        from gargli import business_evidence
        self.sites["sis"].mode = "wrong-instance"
        with self.page() as p, patch.object(business_evidence,"record") as publish:
            self.collect(p)
            record = publish.call_args.kwargs
            witness = [{k:v for k,v in r.items() if k not in
                        {"challenge","method","request_sha256","request_body_sha256"}} for r in record["responses"]]
            with self.assertRaises(ValueError):
                design_components.witnesses(self.definition, "grant", witness, record["document_url_sha256"])

    def test_private_packet_rescore_observed_pass_fail_and_wrong_request(self):
        from gargli import business_evidence
        from gargli.design_state_service import request_fingerprint

        members = self.definition["members"]
        snapshot = members["module"]["snapshot"]
        required = {name: [request_fingerprint("GET", route["origin"] + route["path"] +
                                               ("?role=clerk" if name == "sis" else ""))]
                    for name, route in self.routes.items()}
        definition = {**self.definition, "purpose":"business-cases-v1", "target_snapshot":snapshot,
                      "required_requests":{"grant":required}}
        binding = {"environment":"dev", "probe_timeout_seconds":3, "component_set":definition}
        expected = design_components.expected(binding, snapshot)
        phase = design_components.observe(expected, members)
        self.assertEqual(phase["reason"], "VERIFIED")
        for mode, status in [("correct","PASS"), ("business-defect","FAIL"), ("wrong-instance","UNVERIFIED"),
                             ("wrong-request","UNVERIFIED"), ("after-replaced","UNVERIFIED")]:
            self.sites["sis"].mode = mode
            self.sites["module"].mode = mode
            with self.subTest(mode=mode), business_evidence.invocation(binding,snapshot,"4"*64,"a"*32,["grant"]) as batch:
                self.assertEqual(batch.select(phase), ["grant"])
                self.req = batch.request
                self.challenge = self.req["cases"]["grant"]
                with self.page() as page:
                    if mode=="wrong-request":
                        before = self.sites["sis"].counter
                        with self.assertRaises(ValueError):
                            self.collect(page)
                        self.assertEqual(self.sites["sis"].counter, before)
                        self.assertEqual(list(batch.packets.iterdir()), [])
                        continue
                    actual = self.collect(page)
                self.assertEqual(set(actual), {"id","status","packet_sha256"})
                private = next(batch.packets.iterdir()).read_bytes()
                self.assertEqual(digest(private), actual["packet_sha256"])
                for secret in (b"role=clerk", b"fixture-key", b"127.0.0.1", b"BUSINESS_OUTCOME"):
                    self.assertNotIn(secret, private)
                after = phase
                if mode == "after-replaced":
                    deployed = {**members,"sis":{**members["sis"], "instance":"f"*64}}
                    after = design_components.observe(expected, deployed)
                audit = {"expected":expected, "before":phase, "after":after}
                row = batch.score({"cases":[actual]}, audit)["grant"]
                self.assertEqual(row["status"], status, row["code"])
                if status in ("PASS","FAIL"):
                    self.assertEqual(row["business_attribution"]["members"], ["cms","module","sis"])

    def test_bare_dom_or_old_response_cannot_attest(self):
        from gargli import business_evidence
        with self.page() as first, self.page() as invalid, self.page() as other:
            old = self.open(first, "grant")
            def wrong_receipt(page, case):
                self.open(page, case)
                return old
            with patch.object(business_evidence,"record") as publish:
                with self.assertRaises(ValueError):
                    self.collect(other, open_state=wrong_receipt)
                with self.assertRaises(ValueError):
                    self.collect(invalid, open_state=lambda page,_:page.set_content("<output>correct</output>"))
                publish.assert_not_called()
