"""Synthetic checker/transport receipts; only a frozen rule may certify a business response."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gargli import adapters, business_evidence, design_components, inputs


def digest(text):
    return sha256(text.encode()).hexdigest()


class BusinessRuntime(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.snapshot = digest("source")
        self.contract = digest("contract")
        self.run_id = "a"*32
        self.members = {k: {"service":k,"environment":"dev","deployment":digest(k+"deployment"),
                            "snapshot":self.snapshot if k=="front" else digest(k+"source")}
                        for k in ("cms","front","sis")}
        self.routes = {k:{"origin":"https://"+k+".invalid","path":"/"+k,
                          "member":k,"resource_types":[t]}
                       for k,t in (("cms","document"),("front","script"),("sis","fetch"))}
        self.required = {"menu":["cms","front"], "detail":["cms","front","sis"]}
        self.binding = {"environment":"dev","probe_timeout_seconds":1,
                        "component_set":{"purpose":"business-cases-v1","target_snapshot":self.snapshot,
                                         "members":self.members, "routes":self.routes,
                                         "required_routes":self.required,
                                         "required_requests":{case:{k:[self.row(case,k)["request_sha256"]] for k in keys}
                                                              for case,keys in self.required.items()}}}
        self.spec = {"target_mode":"external-service","format":"cases-json",
                     "argv":["unused"],"service_binding":self.binding,"timeout_seconds":10}
        self.probes=[]
        self.selected=[]
        self.patch_row=lambda case,rows: None
        self.patch_report=lambda report: None
        self.missing=set()
        self.exit_code=0
        self.observed="synthetic private note with secret-marker"

    def row(self, case, route, challenge=None):
        spec=self.routes[route]
        base=spec["origin"]+spec["path"]
        url_digest=digest(base+"?case="+case)
        body=digest("")
        return {"url_sha256":url_digest,"status":200,"resource_type":spec["resource_types"][0],
                "service_identity":deepcopy(self.members[route]),"route_sha256":design_components.route_digest(base),
                "body_sha256":digest("public payload "+route),"receipt_sha256":digest(str(challenge)+case+route),
                "route":route,"member":route,"method":"GET","request_body_sha256":body,
                "request_sha256":inputs.digest(["GET",url_digest,body]),"challenge":challenge}

    def invoke(self,spec,root,buffers,*,phase,**kwargs):
        if phase=="identity":
            self.assertNotIn("business_request",kwargs)
            output={"component_identities":self.probes.pop(0) if self.probes else self.members}
        else:
            self.selected.append(kwargs["requested_cases"])
            req=json.loads(kwargs["business_request"].read_bytes())
            self.assertNotIn("members",req)
            output={"cases":[]}
            for case,ch in req["cases"].items():
                if case in self.missing: continue
                rows=[self.row(case,k,ch) for k in self.required[case]]
                self.patch_row(case,rows)
                packet = business_evidence.record(req,case,status="FAIL" if case=="detail" else "PASS",
                                                  observed=self.observed,responses=rows,
                                                  document_url_sha256=rows[0]["url_sha256"])
                output["cases"].append(packet)
            self.patch_report(output)
        buffers["stdout"].extend(json.dumps(output).encode())
        return (self.exit_code if phase=="check" else 0), "EXITED"

    def check(self):
        with patch.object(adapters,"_execute",side_effect=self.invoke):
            return adapters.run_checker(self.spec,list(self.required),self.root,
                                        service_snapshot=self.snapshot,service_contract=self.contract,service_run=self.run_id)

    def test_verdict_preserved_only_when_every_business_transaction_is_verified(self):
        run=self.check()
        self.assertEqual({k:r["status"] for k,r in run["cases"].items()},{"menu":"PASS","detail":"FAIL"})
        self.assertNotIn("secret-marker",repr(run))
        self.assertNotIn("https://",repr(run))
        detail=run["cases"]["detail"]["business_attribution"]
        self.assertEqual(detail["members"],["cms","front","sis"])
        self.assertEqual(detail["response_count"],3)
        self.assertEqual(set(s["member"] for s in detail["responses"]),set(self.members))
        self.assertTrue(all("challenge" not in row for row in detail["responses"]))

    def test_cross_case_replay_invalidates_both_claimants(self):
        def replay(case,rows): rows[0]["receipt_sha256"]=digest("one old transaction")
        self.patch_row=replay
        self.assertEqual({r["code"] for r in self.check()["cases"].values()},{"BUSINESS_RESPONSE_REPLAY"})

    def test_replacement_before_limits_dispatch_and_after_only_blocks_affected_case(self):
        replaced=deepcopy(self.members)
        replaced["sis"]["deployment"]=digest("rolled")
        self.probes=[replaced,deepcopy(self.members)]
        first=self.check()["cases"]
        self.assertEqual(self.selected,[["menu"]])
        self.assertEqual((first["menu"]["status"],first["detail"]["code"]),("PASS","BUSINESS_COMPONENT_BEFORE_UNVERIFIED"))
        self.probes=[deepcopy(self.members),replaced]
        second=self.check()["cases"]
        self.assertEqual((second["menu"]["status"],second["detail"]["code"]),("PASS","BUSINESS_COMPONENT_AFTER_UNVERIFIED"))

    def test_unavailable_probe_member_preserves_other_verified_cases(self):
        partial = {member: identity for member, identity in self.members.items() if member != "sis"}
        self.probes = [partial, deepcopy(self.members)]
        first = self.check()["cases"]
        self.assertEqual(self.selected, [["menu"]])
        self.assertEqual((first["menu"]["status"], first["detail"]["status"]), ("PASS", "UNVERIFIED"))
        self.probes = [deepcopy(self.members), partial]
        second = self.check()["cases"]
        self.assertEqual((second["menu"]["status"], second["detail"]["code"]),
                         ("PASS", "BUSINESS_COMPONENT_AFTER_UNVERIFIED"))

    def test_missing_duplicate_and_wrong_business_request_do_not_erase_verified_sibling(self):
        for issue in ("missing","duplicate","extra-request","different-request","different-deployment"):
            with self.subTest(issue=issue):
                def edit(case,rows):
                    if case!="detail": return
                    if issue=="extra-request":
                        rows.append(dict(rows[-1],receipt_sha256=digest("extra transaction")))
                    elif issue=="different-request":
                        rows[-1]["request_sha256"]=self.row("another", "sis")["request_sha256"]
                    elif issue=="different-deployment":
                        rows[-1]["service_identity"]["deployment"]=digest("other")
                self.patch_row=edit
                self.patch_report=(lambda report:report["cases"].append(deepcopy(report["cases"][-1]))) if issue=="duplicate" else lambda report: None
                self.missing={"detail"} if issue=="missing" else set()
                rows=self.check()["cases"]
                self.assertEqual((rows["menu"]["status"],rows["detail"]["status"]),("PASS","UNVERIFIED"))

    def test_stale_parent_binding_and_rewrapped_old_response_never_become_fresh(self):
        saved={}
        def collect(request):
            challenge=request["cases"]["menu"]
            rows=[self.row("menu",k,challenge) for k in self.required["menu"]]
            receipt=business_evidence.record(request,"menu",status="PASS",observed="a",responses=rows,
                                             document_url_sha256=rows[0]["url_sha256"])
            packet_path=Path(request["evidence_root"])/business_evidence._filename("menu")
            saved.update(receipt=receipt,bytes=packet_path.read_bytes(),rows=rows)
        expected=adapters.expected_service_identity(self.binding,self.snapshot)
        obs=design_components.observe(expected,self.members)
        for index in range(2):
            with business_evidence.invocation(self.binding,self.snapshot,self.contract,self.run_id,["menu"]) as batch:
                batch.select(obs)
                if index==0:
                    collect(batch.request)
                else:
                    with self.assertRaises(ValueError):
                        business_evidence.record(batch.request,"menu",status="PASS",observed="a",responses=saved["rows"],
                                                 document_url_sha256=saved["rows"][0]["url_sha256"])
                    (batch.packets/business_evidence._filename("menu")).write_bytes(saved["bytes"])
                    result=batch.score({"cases":[saved["receipt"]]},{"expected":expected,"before":obs,"after":obs})
                    self.assertEqual(result["menu"]["code"],"BUSINESS_CASE_BINDING_MISMATCH")

    def test_checker_exit_cannot_certify_a_product_failure_or_pass(self):
        self.exit_code = 2
        self.assertEqual({row["code"] for row in self.check()["cases"].values()}, {"CHECKER_EXIT"})

    def test_missing_frozen_context_or_snapshot_never_launches(self):
        self.snapshot=digest("different")
        with patch.object(adapters,"_execute",side_effect=AssertionError("unexpected checker")):
            for contract,run in [(None,None),(self.contract,self.run_id)]:
                rows=adapters.run_checker(self.spec,list(self.required),self.root,
                                          service_snapshot=self.snapshot,service_contract=contract,service_run=run)["cases"]
                self.assertEqual({r["status"] for r in rows.values()},{"UNVERIFIED"})
