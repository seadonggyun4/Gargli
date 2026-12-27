"""A real closed HTML select is a specific navigation destination, not generic hidden text."""
from copy import deepcopy
import importlib.util
import json
import unittest

from gargli import control_navigation
from gargli.design_browser import browser_session
import test_reviewed_control_navigation as navigation


OPTIONS = [{"label":"Sample Alpha","value":"key-01","disabled":False,"hidden":False},
           {"label":"Sample Beta","value":"key-02","disabled":True,"hidden":False},
           {"label":"Sample Gamma","value":"key-03","disabled":False,"hidden":True}]


def roster_html(*, change="", host=""):
    opts = ('<option value=key-01 label="Sample Alpha">Alpha</option>'
            '<optgroup label=archived disabled><option value=key-02>Sample Beta</option></optgroup>'
            '<optgroup label=concealed style="display:none"><option value=key-03>Sample Gamma</option></optgroup>')
    if change=="order":
        a,b=opts.split('<optgroup',1)
        opts='<optgroup'+b+a
    if change=="value": opts=opts.replace("key-02","another")
    if change=="label": opts=opts.replace("Sample Beta","Elsewhere")
    if change=="enabled": opts=opts.replace("archived disabled","archived")
    if change=="visible": opts=opts.replace('display:none','display:block')
    title="South" if change=="jurisdiction" else "North"
    return ('<!doctype html><h1>'+title+'</h1><select aria-label="Approved list" id=roster '+host+'>'+
            opts+'</select>')


def expected():
    return {"kind":"select-options","selector":"#roster","options":deepcopy(OPTIONS)}


class SelectRegistration(unittest.TestCase):
    def test_optional_schema_cannot_relax_the_default_visible_list(self):
        config=navigation.outcome("all.html","document")
        control_navigation.validate(config)
        for mutate in ("duplicate","wrong-boolean","unknown","too-many"):
            spec=dict(config, records=expected())
            options=spec["records"]["options"]
            if mutate=="duplicate": options[1]["value"]=options[0]["value"]
            if mutate=="wrong-boolean": options[1]["disabled"]=1
            if mutate=="unknown": spec["records"]["ignore_hidden"]=True
            if mutate=="too-many":
                spec["records"]["options"]=[dict(options[0],value=str(i)) for i in range(513)]
            with self.subTest(mutate=mutate),self.assertRaises(ValueError):
                control_navigation.validate(spec)


@unittest.skipUnless(importlib.util.find_spec("playwright"),"requires Chromium")
class SelectLanding(unittest.TestCase):
    def setUp(self):
        self.run_case=navigation.ReviewedNavigation()
        self.run_case.setUp()
        self.addCleanup(self.run_case.doCleanups)

    def select_contract(self):
        fixture=self.run_case
        fixture.prepare("document","Enter")
        for side in ("reference","target"):
            fixture.contract[side]["outcome"]["records"]=expected()
        fixture.fixture.save()
        (fixture.ref.parent/"all.html").write_text(roster_html())
        return fixture.target.parent/"registered.html"

    def test_enter_lands_on_measured_native_select_in_both_documents_at_zero_pixels(self):
        target=self.select_contract()
        with browser_session() as browser:
            for defect in ("", "order", "jurisdiction"):
                with self.subTest(defect=defect):
                    target.write_text(roster_html(change=defect))
                    state,proof=self.run_case.observe(browser)
                    self.assertEqual(state["changed_pixels"],0)
                    self.assertEqual(proof["input"],[{"key":"Enter","at_control":True}])
                    self.assertTrue(proof["landing"]["select_tab_reached"])
                    self.assertNotIn("Sample Alpha",json.dumps(proof))
                    self.assertNotIn("key-02",json.dumps(proof))
                    self.assertEqual(state["status"],"FAIL" if defect else "PASS",state)
                    if defect:
                        reason="navigation_jurisdiction" if defect=="jurisdiction" else "navigation_record_order"
                        self.assertIn(reason,state["reviewed_controls"][0]["differences"]["target"])

    def test_noninteractive_hosts_and_hidden_non_option_records_cannot_substitute_for_the_control(self):
        from gargli.control_navigation import _landing, _verify_select_focus
        outcome=dict(navigation.outcome("all.html","document"),records=expected())
        with browser_session() as browser:
            page=browser.new_page()
            try:
                cdp=page.context.new_cdp_session(page)
                for defect,host,surround in (("disabled","disabled",""),("inert","inert",""),
                        ("not-focusable","tabindex=-1",""),("hidden","","<style>select{opacity:0}</style>"),
                        ("covered","","<div style='position:fixed;inset:0;background:white'></div>"),
                        ("aria-hidden","","<script>document.body.setAttribute('aria-hidden','true')</script>"),
                        ("ambiguous","","<select id=roster></select>")):
                    with self.subTest(defect=defect):
                        page.set_content(roster_html(host=host)+surround)
                        with self.assertRaises(ValueError):
                            _landing(cdp,outcome,"observed-select")
                page.set_content(roster_html()+"<div style='position:fixed;inset:0;background:white;pointer-events:none'></div>")
                with self.assertRaisesRegex(ValueError, "obstructed"):
                    _verify_select_focus(cdp,page,"#roster","painted-overlay")
                page.set_content(roster_html()+"<script>onkeydown=e=>{if(e.key==='Tab')e.preventDefault()}</script>")
                with self.assertRaises(ValueError):
                    _verify_select_focus(cdp,page,"#roster","trusted-key")
                for defect in ("value","label","visible","enabled"):
                    page.set_content(roster_html(change=defect))
                    self.assertNotEqual(_landing(cdp,outcome,"option-observation")["records"],OPTIONS)
                page.set_content('<h1>North</h1><ol><li hidden>Secret</li></ol>')
                self.assertIsNone(_landing(cdp,navigation.outcome("all.html","document"),"list"))
            finally:
                page.close()
