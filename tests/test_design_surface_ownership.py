"""A supplemental source keeps its own whole-surface evidence inside the reviewed parent."""
import copy
import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from gargli import design_states, inputs
from gargli.design_browser import browser_session
from gargli.design_scope import compile_scope


BASE = """<!doctype html><style>body{margin:0}#stripe{width:140px;height:28px;background:#2828cd}
dialog{position:static;margin:10px;padding:10px}</style><div id="stripe"></div>"""
OPEN = BASE + "<dialog open><button>Save</button></dialog>"


class SurfaceOwnershipTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for folder in ("ref", "app"):
            (self.root / folder).mkdir()
        (self.root / "ref/brief.txt").write_text("Implement the workspace.")
        (self.root / "ref/index.html").write_text(BASE + "<p>Choose</p>")
        (self.root / "ref/selected.html").write_text(OPEN)
        (self.root / "app/index.html").write_text(OPEN)
        initial = dict(region="workspace", reference="ref/index.html", target="app/index.html",
                       reference_selector="body", target_selector="body",
                       viewport={"width":1280, "height":800}, max_changed_fraction=0, geometry_tolerance_px=0)
        self.mapping = dict(parent="FORM", state="opened", reference="ref/selected.html",
                            reference_sha256=hashlib.sha256(OPEN.encode()).hexdigest(),
                            target="app/index.html", viewport=initial["viewport"],
                            reference_selector="body", target_selector="body", actions=[])
        self.manifest = {
            "regions":[{"id":"workspace", "label":"Workspace", "aliases":[]}],
            "cases":[dict(initial, id="initial", state="initial"),
                     dict(initial, id="opened", state="Opened form", reference="ref/selected.html",
                          reference_selector="dialog", target_selector="dialog")],
            "requirements":[{"id":"FORM", "states":[{"case":"initial","kind":"screen"},
                                                   {"case":"opened","kind":"screen"}]}],
            "surface_ownership":[self.mapping]}
        self.config = {"baseline":["ref"], "target":["app"],
                       "design":{"request":"ref/brief.txt","manifest":"ref/manifest.json","state_checker":"trusted"}}

    def compile(self, manifest=None):
        (self.root / "ref/manifest.json").write_text(json.dumps(self.manifest if manifest is None else manifest))
        return compile_scope(self.root, self.config)

    def test_legacy_surface_remains_then_is_mandatory_under_same_id(self):
        original = self.compile({k:v for k,v in self.manifest.items() if k != "surface_ownership"})
        generated, = [c for c in original["cases"] if c["id"].startswith("surface-")]
        self.assertEqual([r["id"] for r in original["items"]], ["FORM","design:"+generated["id"]])
        scope = self.compile()
        self.assertEqual([r["id"] for r in scope["items"]], ["FORM"])
        self.assertEqual(scope["requirements"][0]["states"][-1],
                         {"case":generated["id"], "kind":"screen", "surface_for":"opened"})
        surface, = [c for c in scope["cases"] if c["id"] == generated["id"]]
        self.assertEqual(surface, {**generated, "required_visible":{"reference_selector":"dialog",
                                                                    "target_selector":"dialog"}})
        self.assertEqual(original["cases"][:2], scope["cases"][:2])

    def test_exact_identity_and_complete_unique_mapping(self):
        for field, value in (("parent","OTHER"),("state","unknown"),("state","initial"),
                             ("reference_sha256","1"*64),("reference","ref/index.html"),("target","app/other.html"),
                             ("viewport",{"width":1280,"height":801}),("reference_selector","dialog"),
                             ("target_selector","main"),("actions",[{"kind":"click"}]),
                             ("viewport",{"width":1280.0,"height":800}),("max_changed_fraction",1)):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                candidate = copy.deepcopy(self.manifest)
                candidate["surface_ownership"][0][field] = value
                self.compile(candidate)
        for key in self.mapping:
            with self.subTest(missing=key), self.assertRaises(ValueError):
                candidate = copy.deepcopy(self.manifest)
                del candidate["surface_ownership"][0][key]
                self.compile(candidate)
        for changes in ([], [self.mapping, self.mapping]):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.compile({**self.manifest,"surface_ownership":changes})
        (self.root / "ref/selected.html").write_text(OPEN+"<!-- revised -->")
        with self.assertRaisesRegex(ValueError, "reference SHA-256"):
            self.compile()

    def test_unassigned_surfaces_and_inventory_cannot_be_dropped(self):
        (self.root / "ref/another.html").write_text(OPEN)
        with self.assertRaisesRegex(ValueError, "DESIGN_COVERAGE_REQUIRED"):
            self.compile()
        case = dict(self.manifest["cases"][1],id="other",state="Another",reference="ref/another.html")
        self.manifest["cases"].append(case)
        self.manifest["requirements"].append({"id":"ANOTHER","states":[{"case":"other","kind":"screen"}]})
        scope = self.compile()
        rows = [item["id"] for item in scope["items"]]
        self.assertEqual(rows[:2], ["FORM","ANOTHER"])
        self.assertTrue(rows[2].startswith("design:surface-"))
        self.assertEqual(len(rows),3)
        self.mapping.update(parent="ANOTHER",state="other")
        with self.assertRaises(ValueError):
            self.compile()

    def test_explicit_cases_cannot_forge_a_generated_witness(self):
        self.manifest["cases"][1]["required_visible"] = {"reference_selector":"html","target_selector":"html"}
        with self.assertRaises(ValueError):
            self.compile()
        self.manifest["cases"][1].pop("required_visible")
        self.manifest["requirements"][0]["states"][0]["surface_for"] = "opened"
        with self.assertRaises(ValueError):
            self.compile()

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "requires the Chromium design extra")
    def test_real_supplement_observes_focal_state_and_differences_outside_it(self):
        self.manifest["requirements"][0]["states"].pop(0)
        scope = self.compile()
        states = scope["requirements"][0]["states"]
        self.assertEqual(len(states),2)
        with browser_session() as browser:
            for variant, markup, expected in (("correct",OPEN,"PASS"),
                    ("outside-css",OPEN.replace("#2828cd","#cc1122"),"FAIL"),
                    ("transparent-owner",OPEN.replace("<dialog open>",'<dialog open style="opacity:0">'),"UNVERIFIED"),
                    ("absent-owner",BASE+"<p>Choose</p>","UNVERIFIED"),
                    ("duplicate-owner",OPEN+"<dialog open>Other</dialog>","UNVERIFIED")):
                with self.subTest(variant=variant):
                    (self.root / "app/index.html").write_text(markup)
                    with design_states.invocation(self.root, ["ref"], ["app"], inputs.inventory(self.root,["ref"]),
                            inputs.inventory(self.root,["app"]), "a"*64, scope["requirements"],
                            scope["cases"]) as (path,batch):
                        request=json.loads(path.read_bytes())
                        proofs=[]
                        for state in states:
                            child=state["case"]
                            case, = (c for c in request["cases"] if c["id"] == child)
                            captures={}
                            for side in ("reference","target"):
                                context=browser.new_context(viewport=case["viewport"],device_scale_factor=1)
                                try:
                                    page=context.new_page()
                                    entry=Path(request["source_root"])/case[side]
                                    page.goto(entry.as_uri())
                                    captures[side]=design_states.capture_screen(request,"FORM",child,side,page,
                                                          input_sha256=hashlib.sha256(entry.read_bytes()).hexdigest())
                                except ValueError:
                                    if side != "target" or expected != "UNVERIFIED":
                                        raise
                                finally:
                                    context.close()
                            if "target" in captures:
                                proofs.append(design_states.record_state(request,"FORM",child,
                                                  reference=captures["reference"],current=captures["target"]))
                        def score(receipts):
                            return batch.score({"cases":[{"id":"FORM","status":"OBSERVED","states":receipts}]},
                                               ["FORM"])["FORM"]
                        result=score(proofs)
                        self.assertEqual(result["status"],expected,result)
                        if variant == "outside-css":
                            self.assertEqual([r["status"] for r in result["state_results"]],["PASS","FAIL"])
                            self.assertGreater(result["state_results"][1]["changed_pixels"],0)
                        elif variant == "correct":
                            self.assertEqual(score(proofs[:1])["status"],"UNVERIFIED")
                        else:
                            self.assertEqual(result["state_results"][-1]["status"],"UNVERIFIED")


if __name__ == "__main__":
    unittest.main()
