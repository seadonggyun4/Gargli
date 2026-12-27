"""Real Chromium checks the URL, jurisdiction and ordered records reached by an actual activation."""
from contextlib import contextmanager
from copy import deepcopy
from functools import partial
from hashlib import sha256
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
from threading import Thread
import unittest
from unittest.mock import patch

from gargli import control_navigation, design_states, inputs
from gargli.design_browser import browser_session
from gargli.design_scope import compile_scope
from gargli.preflight import inspect_readiness
from gargli.service import Service
import test_reviewed_control_flow as flow


def landing(jurisdiction="North",records=("N-2","N-7")):
    return "<main><h1>"+jurisdiction+"</h1><ol>"+"".join("<li>"+v+"</li>" for v in records)+"</ol></main>"


def outcome(url, mode):
    return {"kind":"navigation","url":url,"mode":mode,
            "jurisdiction":{"selector":"h1","text":"North"},
            "records":{"selector":"ol > li","values":["N-2","N-7"]}}


@contextmanager
def serve(stage):
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self,*args):
            pass
    server=ThreadingHTTPServer(("127.0.0.1",0),partial(Handler,directory=stage))
    thread=Thread(target=server.serve_forever,kwargs={"poll_interval":0.05},daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:"+str(server.server_port)
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@unittest.skipUnless(importlib.util.find_spec("playwright"), "requires the Chromium design extra")
class ReviewedNavigation(unittest.TestCase):
    def setUp(self):
        self.fixture=flow.ReviewedControlFlow()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.ref_url="all.html?district=north#records"
        self.prod_url="registered.html?district=north#records"
        self.config=self.fixture.f.config
        self.root=self.fixture.f.root
        self.contract=self.fixture.contract
        self.ref=self.fixture.ref
        self.target=self.fixture.target
        # The landing page is also an independently retained source screen. This
        # fixture tests the opening screen's transition and leaves that row intact.
        initial=self.fixture.f.manifest["cases"][0]
        self.fixture.f.manifest["cases"].append({
            **initial,"id":"records-screen","state":"records","reference":"reference/all.html",
            "target":"product/registered.html","reference_selector":"body","target_selector":"body"})
        self.fixture.f.manifest["requirements"].append({
            "id":"roster","states":[{"case":"records-screen","kind":"screen"}]})

    def prepare(self,mode="document",key="Enter",*,url=None,jurisdiction="North",records=("N-2","N-7"),
                block_key=False,route_only=False):
        target_url=url or self.prod_url
        def markup(route,name,script=""):
            return ('<!doctype html><meta charset="utf-8"><main><a id="all" href="'+route+'" aria-label="'+name+
                    '">All records</a></main>'+ (landing() if route_only else "") +'<script>'+script+'</script>')
        self.ref.write_text(markup(self.ref_url,"List of records"))
        body=landing(jurisdiction,records)
        (self.ref.parent/"all.html").write_text(landing())
        (self.target.parent/"registered.html").write_text(body)
        script=""
        if mode=="spa":
            change="" if route_only else "document.body.innerHTML="+json.dumps(body)
            script='all.onclick=(e)=>{e.preventDefault();history.pushState(null,"",all.href);'+change+'};'
        if block_key:
            script+="all.addEventListener('keydown',e=>e.preventDefault());"
        self.target.write_text(markup(target_url,"All records",script))
        for side,url_,mode_,name in (("reference",self.ref_url,"document","List of records"),
                                      ("target",self.prod_url,mode,"All records")):
            self.contract[side]={"selector":"#all","name":name,"role":"link","kind":"activate",
                                 "position":1,"visible_text":"All records","key":key,"outcome":outcome(url_,mode_)}
        self.contract["reference_sha256"]=sha256(self.ref.read_bytes()).hexdigest()
        self.fixture.save()

    def observe(self,browser):
        scope=compile_scope(self.root,self.config)
        baseline,target=self.config["baseline"],self.config["target"]
        with design_states.invocation(self.root,baseline,target,inputs.inventory(self.root,baseline),
                inputs.inventory(self.root,target),"a"*64,scope["requirements"],scope["cases"]) as (path,batch):
            req=json.loads(path.read_bytes())
            case=scope["cases"][0]
            sides={}
            with serve(req["source_root"]) as origin:
                for side in ("reference","target"):
                    ctx=browser.new_context(viewport=case["viewport"],device_scale_factor=1)
                    try:
                        page=ctx.new_page()
                        response=page.goto(origin+"/"+case[side])
                        digest=sha256(response.body()).hexdigest()
                        sides[side]=design_states.capture_screen(req,"screen",case["id"],side,page,input_sha256=digest)
                    finally:
                        ctx.close()
            proof=design_states.record_state(req,"screen",case["id"],reference=sides["reference"],current=sides["target"])
            state=batch.score({"cases":[{"id":"screen","status":"OBSERVED","states":[proof]}]},["screen"])["screen"]["state_results"][0]
            self.binding=design_states._binding(req,"screen",case["id"])
            return state,sides["target"]["payload"]["reviewed_controls"][0]["activation"]

    def test_keyboard_and_pointer_land_on_reviewed_document_and_spa(self):
        with browser_session() as browser:
            for mode,key in (("document","Enter"),("spa","Click")):
                with self.subTest(mode=mode,key=key):
                    self.prepare(mode,key)
                    state,proof=self.observe(browser)
                    self.assertEqual((state["status"],state.get("changed_pixels")),("PASS",0),state)
                    self.assertEqual(proof["input"],[{"key":key,"at_control":True}])
                    self.assertEqual(proof["mode"],mode)
                    contract=self.contract["target"]["outcome"]
                    for binding,side,key_id in (({**self.binding,"snapshot":"c"*64},"target",self.contract["id"]),
                                               (self.binding,"reference",self.contract["id"]),
                                               (self.binding,"target","unrelated")):
                        with self.assertRaisesRegex(ValueError,"Incomplete navigation"):
                            control_navigation.verify(binding,side,key_id,contract,proof)

    def test_wrong_route_query_fragment_scope_order_and_input_are_not_a_pass(self):
        with browser_session() as browser:
            for options,reason in (({"url":"registered.html?district=south#records"},"navigation_destination"),
                    ({"url":"registered.html?district=north#wrong"},"navigation_destination"),
                    ({"jurisdiction":"South"},"navigation_jurisdiction"),({"records":("N-7","N-2")},"navigation_record_order"),
                    ({"block_key":True},"navigation_destination"),
                    ({"mode":"spa","route_only":True},"navigation_view_unchanged")):
                with self.subTest(options=options):
                    self.prepare(**options)
                    state,_=self.observe(browser)
                    self.assertEqual((state["status"],state.get("changed_pixels")),("FAIL",0),state)
                    self.assertIn(reason,state["reviewed_controls"][0]["differences"]["target"])

    def test_registration_rejects_ambiguous_second_navigation_or_foreign_origin(self):
        self.prepare()
        second=deepcopy(self.contract)
        second["id"]="second-navigation"
        for side in ("reference","target"):
            second[side].update(selector="#other",position=2)
        self.fixture.f.manifest["control_contracts"].append(second)
        self.fixture.save()
        with self.assertRaisesRegex(ValueError,"one final"):
            compile_scope(self.root,self.config)
        for url in ("https://example.invalid/list","//example.invalid/list","../../other","a#"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                control_navigation.validate(outcome(url,"document"))


class ReviewedPrintReadiness(unittest.TestCase):
    def test_screen_only_print_marks_its_parent_for_missing_or_changed_native_tool(self):
        fixture=flow.ReviewedControlFlow()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        for name in ("reference","target"):
            fixture.contract[name]["outcome"]={"kind":"print_job","identity_label":"Record","expected_ids":["S-1"]}
        fixture.save()
        expected={"pdfinfo":"1"*64,"pdftotext":"2"*64,"pdftoppm":"3"*64}
        state=fixture.f.root/".gargli"/"print-test.db"
        with patch("gargli.control_print.tools_identity",return_value=expected):
            service=Service(fixture.f.path,state)
            service.register(fixture.f.checklist)
        for extractor,code in ((None,"PRINT_RENDERER_UNAVAILABLE"),("5"*64,"PRINT_TOOLCHAIN_CHANGED")):
            with self.subTest(extractor=extractor),patch("gargli.control_print.tools_identity",
                    return_value={**expected,"pdftotext":extractor}):
                result=inspect_readiness(fixture.f.path,state)
                rows={row["id"]:row for row in result["items"]}
                self.assertFalse(result["ready"])
                self.assertIn(code,rows["screen"]["issues"])
                self.assertNotIn(code,rows["feature"]["issues"])
                self.assertIn("CHECKER_CHANGE_REVIEW_REQUIRED", result["issues"])
