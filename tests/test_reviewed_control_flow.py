"""Real Chromium observations of separately reviewed accessible names in an MCP submission."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest

import gargli
from gargli import design_states, inputs
from gargli.design_browser import browser_session
from gargli.design_scope import compile_scope
import test_gargli_state_service as state_service


BUTTON = '<button id="switch" type="button"{attrs}>▶ Next</button>'
OTHER = '<button id="other" type="button">Keep</button>'
HTML = '''<!doctype html><meta charset="utf-8"><style>body{margin:0}main{padding:12px}
#stripe{width:40px;height:16px;background:#255499}</style><main>_BUTTON__OTHER_
<div id="stripe"></div><section id="details" hidden><h1>Details</h1><output id="stage"></output></section></main><script>
document.getElementById('switch').addEventListener('click',()=>{
  document.getElementById('details').hidden=false;
  document.getElementById('stage').textContent='Stage two';
});</script>'''


def page_html(attrs=''):
    return HTML.replace('_BUTTON_',BUTTON.format(attrs=attrs)).replace('_OTHER_',OTHER)


def activate(name):
    return {"selector":"#switch","position":1,"role":"button","name":name,"visible_text":"▶ Next",
            "kind":"activate","key":"Enter","outcome":{"selector":"#stage","before":None,"after":"Stage two"}}


def digest(data):
    return hashlib.sha256(data).hexdigest()


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install Gargli's Chromium design extra")
class ReviewedControlFlow(unittest.TestCase):
    def setUp(self):
        self.f = state_service.RequiredStateService()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.ref=self.f.root/"reference/screen.html"
        self.target=self.f.root/"product/screen.html"
        self.ref.write_text(page_html(),encoding="utf-8")
        self.correct=page_html(' aria-label="Next"')
        self.target.write_text(self.correct,encoding="utf-8")
        # The product's reviewed button name is Next; the inherited fixture's opener is named Details.
        feature = state_service.FUNCTIONAL_CHECK.replace(
            "get_by_role('button', name='Details')", "get_by_role('button', name='Next', exact=True)")
        (self.f.root/"checks/feature.py").write_text(feature,encoding="utf-8")
        self.f.manifest["cases"]=self.f.manifest["cases"][:1]
        self.f.manifest["requirements"][0]["states"]=self.f.manifest["requirements"][0]["states"][:1]
        self.contract={"id":"advance","parent":"screen","case":"initial","reference_sha256":digest(self.ref.read_bytes()),
                       "reference":activate("▶ Next"), "target":activate("Next")}
        self.f.manifest["control_contracts"]=[self.contract]
        self.manifest_file=self.f.root/"reference/manifest.json"
        self.save()
        self.f.path.write_text(json.dumps(self.f.config),encoding="utf-8")

    def save(self):
        self.manifest_file.write_text(json.dumps(self.f.manifest),encoding="utf-8")

    def stdio(self, tool, args):
        packets=[{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25",
                 "capabilities":{},"clientInfo":{"name":"control-contract-test","version":"1"}}},
                 {"jsonrpc":"2.0","method":"notifications/initialized"},
                 {"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":tool,"arguments":args}}]
        checkout = Path(gargli.__file__).resolve().parent.parent == state_service.ROOT
        options = ["-B"] if checkout else ["-I","-B"]
        cwd = state_service.ROOT if checkout else self.f.root
        cmd=[sys.executable,*options,"-m","gargli.mcp","--config",str(self.f.path)]
        run=subprocess.run(cmd,input="".join(json.dumps(p)+"\n" for p in packets),check=True,
                           capture_output=True,text=True,cwd=cwd,timeout=180)
        init,answer=[json.loads(line)["result"] for line in run.stdout.splitlines()]
        self.assertEqual(init["serverInfo"]["name"],"gargli")
        self.assertFalse(answer["isError"],answer)
        return answer["structuredContent"]

    def test_stdio_blocks_wrong_keyboard_destination_then_accepts_reviewed_names(self):
        # The ordinary feature checker verifies the click opens Details in both versions.
        self.target.write_text(self.correct.replace("textContent='Stage two'","textContent='Stage zero'"))
        registered=self.stdio("gargli_register",{"checklist":self.f.checklist})
        self.assertEqual(registered["items"],2)
        self.assertEqual(registered["design_scope"]["required_items"],["screen"])

        def submit(name):
            snapshot=self.stdio("gargli_status",{})["snapshot"]
            result=self.stdio("gargli_submit",{"request_id":name,"contract":registered["contract"],"snapshot":snapshot})
            rows={r["id"]:r for r in result["result"]["items"]}
            self.assertEqual(rows["feature"]["status"],"PASS",rows["feature"])
            self.assertEqual(len(rows["screen"]["state_results"]),1)
            return result,rows["screen"]["state_results"][0]

        bad,state=submit("wrong-keyboard-destination")
        self.assertEqual(bad["current_verdict"],"CHANGES_REQUIRED",state)
        self.assertEqual((state["status"],state["changed_pixels"]),("FAIL",0),state)
        self.assertEqual(state["reviewed_controls"],[{"id":"advance","status":"FAIL",
                                                     "differences":{"target":["action_outcome"]}}],state)
        self.target.write_text(self.correct,encoding="utf-8")
        fixed,state=submit("correct-keyboard-destination")
        self.assertEqual(fixed["current_verdict"],"PASSED",state)
        self.assertEqual((state["status"],state["changed_pixels"]),("PASS",0),state)
        self.assertEqual(state["reviewed_controls"],[{"id":"advance","status":"PASS","differences":{}}])
        self.assertNotEqual(bad["run_id"],fixed["run_id"])
        self.assertEqual(self.stdio("gargli_status",{"request_id":"wrong-keyboard-destination"})["result"],
                         bad["result"])

    def observe(self, browser, *, reset_state=None):
        config=self.f.config
        scope=compile_scope(self.f.root,config)
        baseline=config["baseline"]
        target=config["target"]
        with design_states.invocation(self.f.root,baseline,target,inputs.inventory(self.f.root,baseline),
                inputs.inventory(self.f.root,target),"a"*64,scope["requirements"],scope["cases"]) as (path,batch):
            request=json.loads(path.read_bytes())
            case,=scope["cases"]
            records={}
            for side in ("reference","target"):
                ctx=browser.new_context(viewport=case["viewport"],device_scale_factor=1)
                try:
                    entry=Path(request["source_root"])/case[side]
                    page=ctx.new_page()
                    page.goto(entry.as_uri())
                    required = {"input_sha256":digest(entry.read_bytes())}
                    if reset_state is not None:
                        required["reset_state"] = reset_state
                    records[side]=design_states.capture_screen(request,"screen",case["id"],side,page,**required)
                finally:
                    ctx.close()
            proof=design_states.record_state(request,"screen",case["id"],reference=records["reference"],
                                             current=records["target"])
            return batch.score({"cases":[{"id":"screen","status":"OBSERVED","states":[proof]}]},
                               ["screen"])["screen"]["state_results"][0]

    def test_unreviewed_fields_and_semantics_keep_blocking_even_when_pixels_agree(self):
        variants={
            "wrong target AX name":self.correct.replace('aria-label="Next"','aria-label="Other"'),
            "role":self.correct.replace('aria-label="Next"','role="switch" aria-label="Next"'),
            "missing keyboard focus":self.correct.replace('aria-label="Next"','tabindex="-1" aria-label="Next"'),
            "disabled":self.correct.replace('aria-label="Next"','disabled aria-label="Next"'),
            "wrong ordering":self.correct.replace(BUTTON.format(attrs=' aria-label="Next"')+OTHER,
                                                  OTHER+BUTTON.format(attrs=' aria-label="Next"')),
            "undeclared sibling name":self.correct.replace('id="other"','id="other" aria-label="Unexpected"'),
            "no effect":self.correct.replace("document.getElementById('stage').textContent='Stage two';",""),
            "only pointer works":self.correct.replace("<script>","<script>document.getElementById('switch')."
                                   "addEventListener('keydown',e=>{if (e.key==='Enter') e.preventDefault()});"),
            "visual difference":self.correct.replace("#255499","#995522"),
        }
        with browser_session() as browser:
            for name,html in variants.items():
                with self.subTest(name=name):
                    self.target.write_text(html,encoding="utf-8")
                    state=self.observe(browser)
                    self.assertEqual(state["status"],"FAIL",state)
                    if name=="visual difference":
                        self.assertGreater(state["changed_pixels"],0)
            self.target.write_text(self.correct,encoding="utf-8")
            self.contract["reference"]["name"]="Reference name contradicted by Chromium"
            self.save()
            contradicted=self.observe(browser)
            self.assertEqual((contradicted["status"],contradicted["changed_pixels"]),("FAIL",0),contradicted)
            self.assertIn("reference",contradicted["reviewed_controls"][0]["differences"])
            del self.f.manifest["control_contracts"]
            self.save()
            state=self.observe(browser)
            self.assertEqual((state["status"],state["changed_pixels"],state["controls_match"]),("FAIL",0,False),state)

    def test_two_activations_verify_each_outcome_after_restoring_the_frozen_state(self):
        # Both controls deliberately write the same field, with distinguishable destinations.
        # Native buttons can keep painting the pressed state briefly after Escape.
        # Use a stable fill while preserving the real keyboard focus and activation.
        style = "<style>button{appearance:none;background:white;border:1px solid black}</style>"
        script = """document.getElementById('other').addEventListener('click',()=>{
          document.getElementById('details').hidden=false;
          document.getElementById('stage').textContent='Keep this stage';
        }); document.addEventListener('keydown', event => {
          if (event.key === 'Escape') {
            document.getElementById('details').hidden=true;
            document.getElementById('stage').textContent='';
            document.activeElement.blur();
          }
        });"""
        self.ref.write_text(page_html().replace("</script>", script+"</script>"+style), encoding="utf-8")
        target = self.correct.replace("</script>", script+"</script>"+style)
        self.target.write_text(target,encoding="utf-8")
        expected = {"selector":"#other","position":2,"role":"button","kind":"activate","key":"Space",
                    "name":"Keep","visible_text":"Keep",
                    "outcome":{"selector":"#stage","before":None,"after":"Keep this stage"}}
        self.contract["reference_sha256"]=digest(self.ref.read_bytes())
        self.f.manifest["control_contracts"].append({**self.contract,"id":"keep","reference":expected,"target":expected})
        self.save()
        with browser_session() as browser:
            normal=self.observe(browser,reset_state=lambda p:p.keyboard.press("Escape"))
            self.assertEqual((normal["status"],normal["changed_pixels"]),("PASS",0),normal)
            self.target.write_text(target.replace("textContent='Keep this stage'","textContent='Wrong stage'"))
            wrong=self.observe(browser,reset_state=lambda p:p.keyboard.press("Escape"))
            self.assertEqual(wrong["status"],"FAIL",wrong)
            self.target.write_text(target,encoding="utf-8")
            with self.assertRaises(ValueError):
                self.observe(browser,reset_state=lambda p:p.reload())

    def test_static_marker_and_disabled_controls_keep_their_own_reviewed_semantics(self):
        # Give both elements the same literal appearance, including the disabled state.
        css = """<style>#switch{appearance:none;display:inline-block;vertical-align:top;box-sizing:border-box;
                    padding:2px 5px;border:0;color:black;background:white;font:14px/20px sans-serif}</style>"""
        clickable_span = page_html().replace(BUTTON.format(attrs=""),'<span id="switch">▶ Next</span>')
        reference_static = clickable_span.partition("<script>")[0]
        with browser_session() as browser:
            for kind in ("static", "disabled"):
                with self.subTest(kind=kind):
                    if kind == "static":
                        expected = {"selector":"#switch","position":1,"role":"static","name":"",
                                    "visible_text":"▶ Next","kind":"static"}
                        actual = activate("Next")
                        before, after = reference_static, self.correct
                    else:
                        expected = {k:v for k,v in activate("▶ Next").items() if k not in ("key","outcome")}
                        expected["kind"]="disabled"
                        actual = {**expected,"name":"Next"}
                        before, after = page_html(" disabled"), page_html(' disabled aria-label="Next"')
                    self.ref.write_text(before.replace("</style>","</style>"+css),encoding="utf-8")
                    self.target.write_text(after.replace("</style>","</style>"+css),encoding="utf-8")
                    self.contract.update(reference=expected,target=actual,reference_sha256=digest(self.ref.read_bytes()))
                    self.save()
                    result=self.observe(browser)
                    self.assertEqual((result["status"],result["changed_pixels"]),("PASS",0),result)
                    if kind == "static":
                        self.ref.write_text(clickable_span.replace("</style>","</style>"+css),encoding="utf-8")
                        self.contract["reference_sha256"]=digest(self.ref.read_bytes())
                        self.save()
                        self.assertNotEqual(self.observe(browser)["status"],"PASS")
                    if kind == "disabled":
                        self.target.write_text(self.correct.replace("</style>","</style>"+css),encoding="utf-8")
                        self.assertEqual(self.observe(browser)["status"],"FAIL")


if __name__ == "__main__":
    unittest.main()
