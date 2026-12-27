"""Compile the same approved requirement inventory locally and against a deployed component set."""
import copy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from gargli import design_scope, inputs
from gargli.service import Service


class DeployedStateScope(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for folder in ("original","dist","checks"):
            (self.root/folder).mkdir()
        for folder in ("original","dist"):
            (self.root/folder/"order.html").write_text(
                "<header>Host bar</header><main><button>Open</button><dialog>Confirm</dialog></main>")
        (self.root/"original/request.txt").write_text("Omit top bar.")
        (self.root/"checks/collector.py").write_text("raise RuntimeError('Registration cannot invoke me.')")
        body = {"region":"order", "reference":"original/order.html", "target":"dist/order.html",
                "reference_selector":"body","target_selector":"body","max_changed_fraction":0,
                "geometry_tolerance_px":0,"viewport":{"width":1280,"height":800}}
        self.manifest = {
            "regions":[{"id":"order","label":"Application form","aliases":[]},
                       {"id":"bar","label":"top bar","aliases":[],"reference_selector":"header",
                        "target_selector":"header"}],
            "cases":[dict(body,id="closed",state="Ready"), dict(body,id="open",state="In dialog",
                     reference_selector="dialog",target_selector="dialog",actions=[
                         {"kind":"click","reference_selector":"button","target_selector":"button"}]),
                     dict(body,id="top",region="bar",reference_selector="header",target_selector="header")],
            "requirements":[{"id":"FORM","states":[{"case":"closed","kind":"screen"},
                            {"case":"open","kind":"keyboard","keys":["Tab","Enter"]}]}]}
        self.collector = {"format":"cases-json","version":"1","argv":[sys.executable,"checks/collector.py"]}
        self.components = {
            "target_snapshot":inputs.inventory(self.root,["dist"]),
            "members":{}, "routes":{}, "required_routes":{"closed":["doc","css"],"open":["doc","css"]}}
        for name, path, kind, source in (("doc","/orders","document","a"*64),
                                          ("css","/order.css","stylesheet",self.components["target_snapshot"])):
            self.components["members"][name] = {
                "service":name,"environment":"dev","snapshot":source,"deployment":"d"*64}
            self.components["routes"][name] = {
                "origin":f"https://{name}.invalid","path":path,"resource_types":[kind],"member":name}
        self.config = {"task":"order","root":".","environment":"dev","baseline":["original","checks"],
                       "target":["dist"],"project_scope":"ui","design":{"request":"original/request.txt",
                       "manifest":"original/views.json","external_checker":"wire"},"checkers":{"wire":{
                       **self.collector,"target_mode":"external-service","service_binding":{
                       "environment":"dev","probe_timeout_seconds":2,"component_set":self.components}}}}
        self.checklist={"request":"Implement the order form","include":["order"],"exclude":[],"items":[]}

    def files(self, config=None):
        (self.root/"original/views.json").write_text(json.dumps(self.manifest))
        path = self.root/"gargli.json"
        path.write_text(json.dumps(config or self.config))
        return path

    def scope(self, config=None):
        checked, root, _ = inputs.settings(self.files(config))
        return design_scope.compile_scope(root, checked)

    def test_local_and_deployed_freeze_identical_children_thresholds_exclusions_and_parent(self):
        local = copy.deepcopy(self.config)
        local["checkers"] = {"local":dict(self.collector,target_mode="local-process")}
        local["design"].pop("external_checker")
        local["design"]["state_checker"]="local"
        a,b = self.scope(local),self.scope()
        for key in ("cases","requirements","excluded","excluded_cases","manifest_sha256"):
            self.assertEqual(a[key],b[key],key)
        self.assertEqual(b["excluded_cases"],["top"])
        self.assertEqual([r["max_changed_fraction"] for r in b["cases"]],[0,0])
        self.assertEqual([(r["id"],r["case"],r["checker"]) for r in b["items"]],[("FORM","FORM","wire")])

    def test_registration_requires_routes_for_every_retained_child_and_no_others(self):
        for ids in (("FORM",), ("closed",), ("closed","open","top"), ("closed","open","other")):
            with self.subTest(ids=ids):
                self.components["required_routes"]={name:["doc","css"] for name in ids}
                with self.assertRaisesRegex(ValueError,"exactly the generated design cases"):
                    Service(self.files(), self.root/"history.db").register(self.checklist)
        self.components["required_routes"] = {name:["doc","css"] for name in ("closed","open")}
        registered=Service(self.files(), self.root/"history.db").register(self.checklist)
        self.assertEqual(registered["items"],1)
        self.assertEqual(registered["design_scope"]["required_items"],["FORM"])

    def test_legacy_single_binding_supported_only_without_grouped_states(self):
        self.config["checkers"]["wire"]["service_binding"]={
            "service":"single","environment":"dev","deployment":"d"*64,"probe_timeout_seconds":2}
        with self.assertRaisesRegex(ValueError,"component_set"):
            self.scope()
        del self.manifest["requirements"]
        self.assertEqual([(r["id"],r["case"],r["checker"]) for r in self.scope()["items"]],
                         [("design:closed","closed","wire"),("design:open","open","wire")])

    def test_101_states_add_14_visual_rows_to_152_deployment_items(self):
        initial, _, omitted = self.manifest["cases"]
        self.manifest["cases"] = [omitted]
        self.manifest["requirements"] = []
        self.components["required_routes"] = {}
        for number in range(14):
            group = {"id": f"FORM-{number}", "states": []}
            for index in range(8 if number < 3 else 7):
                child = f"view-{number}-{index}"
                self.manifest["cases"].append(dict(initial, id=child, state=f"State {index}"))
                group["states"].append({"case": child, "kind": ("screen","keyboard","a4")[index % 3]})
                self.components["required_routes"][child] = ["doc","css"]
            self.manifest["requirements"].append(group)
        self.config["checkers"]["business"] = dict(
            self.collector, argv=[sys.executable,"checks/collector.py","--business"], target_mode="local-process")
        self.checklist["items"] = [
            {"id": f"functional-{i}", "case": f"case-{i}", "checker": "business",
             "basis": "Business requirement", "expectation": "Observed scenario",
             "evidence_requirements": ["case_result"]} for i in range(152)]
        registered = Service(self.files(), self.root/"history.db").register(self.checklist)
        self.assertEqual(registered["items"], 166)
        self.assertEqual(registered["design_scope"]["excluded_cases"], ["top"])
        self.assertEqual(registered["design_scope"]["requirements"], self.manifest["requirements"])
        self.assertEqual(len(registered["design_scope"]["required_items"]), 14)
        self.assertEqual(len(self.components["required_routes"]), 101)

    def test_mixed_keeps_ungrouped_rows_and_guards_unsupported_count_proof(self):
        self.manifest["requirements"][0]["states"].pop()
        self.assertEqual([(r["id"],r["case"]) for r in self.scope()["items"]],
                         [("FORM","FORM"),("design:open","open")])
        self.manifest["cases"][1]["toggle_count"]={
            "buttons":"button","value":"#count","rows":"tbody tr","key":"data-id","basis":"Visible row count"}
        with self.assertRaisesRegex(ValueError,"toggle_count"):
            self.scope()
        self.manifest.pop("requirements")
        self.assertIn("toggle_count",self.scope()["cases"][1])

    def test_collector_identity_and_roles_cannot_be_injected_by_state(self):
        state=self.manifest["requirements"][0]["states"][0]
        for key in ("origin","account_role","service_identity","deployment","status"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                state[key]="claimed"
                try:
                    self.scope()
                finally:
                    del state[key]
