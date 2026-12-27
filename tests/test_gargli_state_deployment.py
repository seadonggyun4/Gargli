"""Independent verification of state-local deployment provenance in the official scorer."""
import copy
import json
import pathlib
import tempfile
import unittest

from gargli import design_components, design_state_service, design_states, inputs
from test_component_set_contract import identity, route, sha
import test_gargli_design_states as local_tests


class DeployedStates(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        for name in ("ref.html", "app.html"):
            (self.root / name).write_text(name)
        self.snapshot = inputs.inventory(self.root, ["app.html"])
        self.groups = [{"id":"body","states":[{"case":"form","kind":"screen"},{"case":"record","kind":"screen"}]}]
        self.cases = [{"id":c,"region":"main","state":c,"reference":"ref.html","target":"app.html",
                       "viewport":{"width":160,"height":120},"max_changed_fraction":0,"geometry_tolerance_px":0}
                      for c in ("form","record")]
        self.members = {name:identity(name) for name in ("cms","static","sis")}
        self.members["static"]["snapshot"] = self.snapshot
        self.members["sis"].update(deployment_kind="docker-compose-image-config", instance=sha("container"))
        definition = {"target_snapshot":self.snapshot,"members":self.members,
                      "routes":{"document":route("/page","document","cms"),
                                "asset":route("/style","stylesheet","static"),
                                "data":route("/records","fetch","sis")},
                      "required_routes":{"form":["document","asset"],"record":["document","asset","data"]}}
        self.binding = {"environment":"dev","probe_timeout_seconds":1,"component_set":definition}
        self.expected = design_components.expected(self.binding, self.snapshot)
        self.audit = {"expected":self.expected,
                      **{p:design_components.observe(self.expected, self.members) for p in ("before","after")}}

    def start(self):
        ctx = design_states.invocation(self.root, ["ref.html"], ["app.html"], inputs.inventory(self.root,["ref.html"]),
                                       self.snapshot, sha("contract"), self.groups, self.cases,
                                       service_binding=self.binding)
        path, self.batch = ctx.__enter__()
        self.addCleanup(ctx.__exit__,None,None,None)
        self.request = json.loads(path.read_bytes())

    def side(self, case, rgb):
        frame = local_tests.RequiredStates.frame(self,rgb)
        payload = {"frame":frame}
        binding = design_states._binding(self.request, "body", case)
        return {"binding":binding, "input_sha256":self.snapshot, "side":"target", "payload":payload}

    def packet(self, case, *, rgb=b"abc", change=None):
        target = self.side(case,rgb)
        definition = self.binding["component_set"]
        rows = []
        for key in definition["required_routes"][case]:
            spec = definition["routes"][key]
            url = spec["origin"] + spec["path"]
            url_hash = sha(url)
            receipt = sha(case+"-"+key)
            digest = sha("body-"+key)
            body = sha("")
            rows.append({"route":key,"member":spec["member"],"route_sha256":design_components.route_digest(url),
                         "url_sha256":url_hash,"resource_type":spec["resource_types"][0],"status":200,
                         "service_identity":copy.deepcopy(self.members[spec["member"]]),"body_sha256":digest,
                         "receipt_sha256":receipt, "method":"GET","request_body_sha256":body,
                         "request_sha256":inputs.digest(["GET",url_hash,body])})
        target["deployment"] = {
            "binding_sha256":inputs.digest(target["binding"]), "payload_sha256":inputs.digest(target["payload"]),
            "capture_id":sha("capture-"+case), "document_url_sha256":rows[0]["url_sha256"],
            "target_url_sha256":rows[0]["url_sha256"], "responses":rows}
        if change:
            change(target)
        reference = design_states._envelope(self.request,"body",case,"reference",self.request["entries"]["ref.html"],
                                            {"frame":local_tests.RequiredStates.frame(self)})
        return design_states.record_state(self.request,"body",case,reference=reference,current=target)

    def score(self, a, b, *, audit=True):
        report = {"cases":[{"id":"body", "status":"OBSERVED", "states":[a,b]}]}
        return self.batch.score(report, ["body"], service_audit=self.audit if audit else None)["body"]

    def test_all_services_independently_required_and_local_target_not_staged(self):
        self.start()
        self.assertFalse((pathlib.Path(self.request["source_root"])/"app.html").exists())
        self.assertNotIn(self.members["cms"]["deployment"],json.dumps(self.request))
        with self.assertRaisesRegex(ValueError,"Deployed targets require"):
            design_states._envelope(self.request,"body","form","target",sha("unchecked"),{})
        row = self.score(self.packet("form"),self.packet("record"))
        self.assertEqual(row["status"],"PASS")
        first,last = row["state_results"]
        self.assertEqual(first["deployment_observation"]["members"],["cms","static"])
        self.assertEqual(last["deployment_observation"]["members"],["cms","sis","static"])
        self.assertNotIn("https://example",json.dumps(row))

    def test_wrong_member_or_missing_route_isolated_to_one_state(self):
        for label, mutate in (
            ("foreign-role",lambda p:p["deployment"]["responses"][-1].update(member="static")),
            ("wrong-instance",lambda p:p["deployment"]["responses"][-1]["service_identity"].update(instance=sha("other"))),
            ("missing",lambda p:p["deployment"]["responses"].pop()),
            ("stale-run",lambda p:p["deployment"].update(binding_sha256=sha("prior"))),
            ("swapped-image",lambda p:p["deployment"].update(payload_sha256=sha("other frame"))),
            ("wrong-document",lambda p:p["deployment"].update(document_url_sha256=sha("earlier"))),
            ("redirect",lambda p:p["deployment"]["responses"][-1].update(status=302)),
            ("wrong-request",lambda p:p["deployment"]["responses"][-1].update(request_sha256=sha("previous"))),
            ("content-only",lambda p:p["deployment"]["responses"][-1].update(receipt_sha256=sha("body-data")))):
            with self.subTest(label=label):
                self.start()
                result = self.score(self.packet("form",rgb=b"XYZ"),self.packet("record",change=mutate))
                self.assertEqual(result["status"],"UNVERIFIED")
                self.assertEqual([r["status"] for r in result["state_results"]],["FAIL","UNVERIFIED"])

    def test_rollover_after_preserves_only_unaffected_states(self):
        self.start()
        replaced = copy.deepcopy(self.members)
        replaced["sis"]["instance"] = sha("restart")
        self.audit["after"] = design_components.observe(self.expected,replaced)
        result = self.score(self.packet("form"),self.packet("record"))
        self.assertEqual([r["status"] for r in result["state_results"]],["PASS","UNVERIFIED"])
        self.assertEqual(result["state_results"][1]["code"],"STATE_COMPONENT_AFTER_UNVERIFIED")

    def test_receipt_or_active_document_capture_cannot_be_reused_on_a_sibling(self):
        for change in (lambda p:p["deployment"]["responses"][0].update(receipt_sha256=sha("form-document")),
                       lambda p:p["deployment"].update(capture_id=sha("capture-form"))):
            self.start()
            row = self.score(self.packet("form"),self.packet("record",change=change))
            self.assertEqual([s["code"] for s in row["state_results"]],["STATE_RESPONSE_REPLAY"]*2)

    def test_without_independent_probes_or_target_binding_no_pass(self):
        self.start()
        rows = self.score(self.packet("form"),self.packet("record"),audit=False)
        self.assertEqual([s["code"] for s in rows["state_results"]],["STATE_SERVICE_NOT_VERIFIED"]*2)

    def test_standalone_local_capture_cannot_be_submitted_as_deployed_screen(self):
        self.start()
        row = self.score(self.packet("form"),self.packet("record",change=lambda p:p.pop("deployment")))
        self.assertEqual([s["status"] for s in row["state_results"]],["PASS","UNVERIFIED"])

    def test_same_route_requires_frozen_role_query_and_exact_submission_body(self):
        url = "https://example.invalid/records?notice=demo&scope=local"
        body = b'{"applicant":"demo-17"}'
        desired = design_state_service.request_fingerprint("POST", url, body)
        self.binding["component_set"]["required_requests"] = {"record":{"data":[desired]}}
        self.audit["expected"] = design_components.expected(self.binding, self.snapshot)
        def choose(target, method, address, content):
            row = target["deployment"]["responses"][-1]
            row.update(method=method, url_sha256=sha(address), request_body_sha256=design_states._sha(content),
                       request_sha256=design_state_service.request_fingerprint(method,address,content))
        for method, address, content, expected in (
                ("POST",url,body,"PASS"),
                ("GET",url,body,"UNVERIFIED"),
                ("POST",url.replace("scope=local","scope=city"),body,"UNVERIFIED"),
                ("POST",url,b'{"applicant":"demo-18"}',"UNVERIFIED")):
            with self.subTest(method=method, expected=expected):
                self.start()
                row = self.score(self.packet("form"),
                                 self.packet("record",change=lambda t:choose(t,method,address,content)))
                self.assertEqual([c["status"] for c in row["state_results"]],["PASS",expected])
                if expected == "UNVERIFIED":
                    self.assertEqual(row["state_results"][1]["code"],"STATE_REQUEST_BINDING_MISMATCH")
                self.assertNotIn("demo-17",json.dumps(row))

    def test_foreign_duplicate_empty_request_selections_rejected(self):
        for selection in ({"unknown":{"data":[sha("one")]}},{"form":{"data":[sha("one")]}},
                          {"record":{"data":[sha("x"),sha("x")]}},{"record":{"data":["x"]}},
                          {"record":{"data":[]}},{"record":{}},{}):
            with self.subTest(selection=selection):
                self.binding["component_set"]["required_requests"] = selection
                with self.assertRaises(ValueError):
                    design_components.validate(self.binding)
