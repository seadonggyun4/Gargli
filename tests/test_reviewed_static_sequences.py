"""Correlate adjacent passive labels with independently witnessed buttons at the approved anchor."""
from copy import deepcopy
from hashlib import sha256
import importlib.util
import unittest

from gargli import design_reviewed_controls as controls
from gargli.design_browser import browser_session
import test_reviewed_control_flow as reviewed
import test_reviewed_control_scope as scope_fixture


def declarative(key, anchor, target_slot, ref_selector=None):
    text = "Document " + key
    return {
        "id": key, "parent": "screen", "case": "initial",
        "reference": {"selector":ref_selector or "#"+key,"name":"","kind":"static",
                      "role":"static","visible_text":text,"position":anchor},
        "target": {"selector":"#"+key,"name":"Open "+text,"kind":"activate","role":"button",
                   "visible_text":text,"position":target_slot,"key":"Enter",
                   "outcome":{"selector":"#out","before":"Ready","after":"Opened "+key}},
    }


def render(target, groups, *, broken=None, reverse=False, rename_native=False):
    css = """<style>.doc{appearance:none;display:inline-block;box-sizing:border-box;vertical-align:top;
             border:0;padding:0;margin:0;background:white;color:black;font:14px/26px Arial;width:88px;
             height:26px;text-align:left}</style>"""
    controls_html = "".join(f'<button>Native {i}</button>' for i in range(1,6))
    for number, group in enumerate(groups):
        if number:
            name = ' aria-label="Unexpected native name"' if rename_native else ''
            controls_html += '<button id="native"'+name+'>Ordinary</button>'
        sequence = list(reversed(group)) if reverse and not number else group
        for key in sequence:
            if target:
                dest = ("wrong" if key == broken else key)
                controls_html += (f'<button type="button" class="doc" id="{key}" aria-label="Open Document {key}" '
                                  f'onclick="out.textContent=\'Opened {dest}\'">Document {key}</button>')
            else:
                controls_html += f'<span class="doc" id="{key}">Document {key}</span>'
    return ('<!doctype html><meta charset="utf-8">'+css+'<main>'+controls_html+
            '<output id="out">Ready</output></main>')


class StaticSlotsRegistration(unittest.TestCase):
    def test_only_multiple_static_reference_selectors_can_share_the_same_source_anchor(self):
        fixture = scope_fixture.ReviewedControlScopeTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        rows = [declarative("a",6,6),declarative("b",6,7)]
        for row in rows:
            row.update(case="closed-case", parent="M4-FORM", reference_sha256=fixture.row["reference_sha256"])
        fixture.fixture.manifest["control_contracts"] = rows
        self.assertEqual(fixture.compile()["cases"][0]["control_contracts"],rows)

        for description, edit in (
                ("duplicate product slot", lambda r:r[1]["target"].update(position=6)),
                ("reversed product declaration", lambda r:r[0]["target"].update(position=8)),
                ("duplicate source selector", lambda r:r[1]["reference"].update(selector="#a")),
                ("duplicate stable ID", lambda r:r[1].update(id="a")),
                ("actionable first reference", lambda r:r[0].update(reference=deepcopy(r[0]["target"]))),
                ("actionable second reference", lambda r:r[1].update(reference={**r[1]["target"],"position":6})),
                ("stale source", lambda r:r[1].update(reference_sha256="0"*64))):
            altered = deepcopy(rows)
            edit(altered)
            fixture.fixture.manifest["control_contracts"] = altered
            with self.subTest(description=description), self.assertRaises(ValueError):
                fixture.compile()

    def test_shared_slots_require_complete_dom_order_evidence(self):
        group = [declarative("a",6,6),declarative("b",6,7)]
        spec = group[0]["reference"]
        def digest(text): return sha256(text.encode()).hexdigest()
        row = dict(id="a",position=6,text_sha256=digest("Document a"),widget=False,static=True,tab_index=-1,
                   disabled=False,plain_action=False,focus_reached=False,focus_changes=[],bounds=[0,0,80,20],
                   ax_role="generic",ax_name_sha256=digest(""),exposed=True,activation=None)
        for sequence in (None,[],[["a",6],["a",6]], [["b",6],["other",6]], [["a",6],["b",True]]):
            sample = row if sequence is None else {**row,"static_sequence":sequence}
            with self.subTest(sequence=sequence), self.assertRaises(ValueError):
                controls._evidence(spec,sample,[],group)
        for observed in ([["a",6],["b",7]], [["b",6],["a",6]]):
            self.assertIn("static_order",controls._evidence(spec,{**row,"static_sequence":observed},[],group))
        self.assertEqual(controls._evidence(spec,{**row,"static_sequence":[["a",6],["b",6]]},[],group),[])


@unittest.skipUnless(importlib.util.find_spec("playwright"),"install the Chromium design extra")
class AdjacentStaticControls(unittest.TestCase):
    def setUp(self):
        self.f = reviewed.ReviewedControlFlow()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.groups=[["alpha","beta"],["gamma","delta","epsilon"]]
        self.prepare()

    def prepare(self, *, reverse=False, broken=None, rename_native=False):
        self.f.ref.write_text(render(False,self.groups,reverse=reverse))
        self.f.target.write_text(render(True,self.groups,broken=broken,rename_native=rename_native))
        if reverse:
            # Keep every pixel in place: the reference DOM alone is in the wrong order.
            style = ("<style>main{min-height:160px}.doc{position:absolute;top:80px}"
                     "#alpha{left:20px}#beta{left:120px}</style>")
            for path in (self.f.ref,self.f.target):
                path.write_text(path.read_text().replace("</style>","</style>"+style))
        rows = []
        target_slot = 6
        for anchor, group in enumerate(self.groups,6):
            for key in group:
                rows.append({**declarative(key,anchor,target_slot),
                             "reference_sha256":reviewed.digest(self.f.ref.read_bytes())})
                target_slot += 1
            target_slot += 1  # ordinary source and product widget separates the two groups
        self.f.f.manifest["control_contracts"]=rows
        self.f.save()

    def observe(self,browser):
        def restore(page):
            page.evaluate("() => {out.textContent='Ready'; document.activeElement.blur()}")
        return self.f.observe(browser,reset_state=restore)

    def test_verified_pairs_at_two_distinct_anchors_do_not_mask_other_widgets_or_a_broken_action(self):
        with browser_session() as browser:
            state = self.observe(browser)
            self.assertEqual((state["status"],state["changed_pixels"]),("PASS",0),state)
            self.assertEqual([(row["id"],row["status"]) for row in state["reviewed_controls"]],
                [(key,"PASS") for group in self.groups for key in group])
            self.prepare(broken="beta")
            failed=self.observe(browser)
            self.assertEqual((failed["status"],failed["changed_pixels"]),("FAIL",0),failed)
            self.assertEqual([(r["id"],r["differences"]) for r in failed["reviewed_controls"] if r["status"]=="FAIL"],
                             [("beta",{"target":["action_outcome"]})])
            self.prepare(rename_native=True)
            untouched=self.observe(browser)
            self.assertEqual((untouched["status"],untouched["controls_match"],untouched["changed_pixels"]),
                             ("FAIL",False,0),untouched)

    def test_reversed_source_order_must_fail_and_two_selectors_cannot_claim_one_static_node(self):
        # Rehash the reversed source as if deliberately reviewed: even its genuine digest cannot
        # prove a DOM order contradicted by the operator declaration.
        self.groups=[["alpha","beta"]]
        self.prepare(reverse=True)
        with browser_session() as browser:
            wrong=self.observe(browser)
            self.assertEqual((wrong["status"],wrong["changed_pixels"]),("FAIL",0),wrong)
            for row in wrong["reviewed_controls"]:
                self.assertIn("static_order",row["differences"]["reference"])
            self.prepare()
            rows=self.f.f.manifest["control_contracts"]
            rows[1]["reference"]["selector"]="span#alpha"
            self.f.save()
            with self.assertRaisesRegex(ValueError,"Missing or ambiguous"):
                self.observe(browser)
