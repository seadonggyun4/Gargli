"""Exercise four required review states through the same native parent scorer, offline."""
import base64
from copy import deepcopy
import json
from hashlib import sha256
from tempfile import TemporaryDirectory
from unittest import TestCase

from gargli import control_effects, design_controls, design_states, inputs, png
import test_gargli_required_state_scope as scope_fixture
import test_reviewed_control_packets as widgets
from test_reviewed_static_anchor import declarations


PARENT = "Review"
LABELS = ("pending", "bonus-added", "can-complete", "complete")


def wire_frame(controls, boxes):
    result = []
    for control in controls:
        caps = {"inert":False, "tab_index": 0, **control["capabilities"]}
        states = {**dict.fromkeys(design_controls._STATES), **control["states"]}
        result.append(dict(control, states=states, capabilities=caps, identity=["",""]))
    image = png._encoded([bytes(150*3) for _ in range(20)],150,20,2)
    return {"png":base64.b64encode(image).decode(), "box":{"x":0,"y":0,"width":150,"height":20},
            "extent":{"scrollWidth":150,"scrollHeight":20}, "masked":False,"content":True,
            "controls":result,"boxes":boxes,"effects":[],"styles":{},"tables":None,
            "position_space":"document","origin":{"x":0,"y":0}}


def base_sample(row, side, sequence, offset):
    spec = row[side]
    sample = widgets.ReviewedControlPackets.observation(spec["name"])
    sample.update(id=row["id"], position=spec["position"], bounds=[offset*10,0,9,20],
                  text_sha256=widgets.digest(spec["visible_text"]))
    if side == "reference" and row["id"] in {key for key,_ in sequence}:
        sample["static_sequence"] = deepcopy(sequence)
    if spec["kind"] == "static":
        sample.update(widget=False, static=True, ax_role="generic", plain_action=False,
                      activation=None, tab_index=-1, focus_reached=False)
    elif spec["kind"] == "activate":
        outcome = spec["outcome"]
        sample["activation"].update(before=widgets.digest(outcome["before"]), after=widgets.digest(outcome["after"]))
    return sample


def widget_workflow(name, role, slot, initial, steps, disabled):
    return {"kind":"workflow","selector":"#"+name, "role":role,"name":name,"visible_text":name,
            "position":slot, "workflow":{"disabled":disabled,"initial":initial,
                                       "steps":[{"kind":"lock"}] if disabled else steps}}


def response(method, **fields):
    return {"kind":"response","method":method,"url":"https://example.invalid/review/demo",
            "status":200,"request_body_sha256":sha256(b'{"memo":"updated"}' if method=="PUT" else b"").hexdigest(),
            "fields":{"/"+k:v for k,v in fields.items()}}


def observed_workflow(binding, side, row):
    spec=row[side]
    fixed=spec["workflow"]
    events=[]
    for step in fixed["steps"]:
        event_id=inputs.digest([binding,side,row["id"],len(events)])
        event={**step,"event_id":event_id}
        if step["kind"] in ("type","press"):
            event["trusted"]=True
        elif step["kind"]=="lock":
            event.update(attempted=True,disabled=True,tab_reached=False,before=fixed["initial"],
                         after=fixed["initial"],write_count=0)
        elif step["kind"]=="response":
            fields=event.pop("fields")
            body=json.dumps({pointer[1:]:value for pointer,value in fields.items()}).encode()
            event.update(body=base64.b64encode(body).decode(),receipt_sha256=inputs.digest([event_id,"response"]))
        events.append(event)
    return {"kind":"workflow","binding_sha256":control_effects.stamp(binding,side,row["id"],spec),
            "initial":fixed["initial"],"events":events}


class FourReviewStates(TestCase):
    def setUp(self):
        self.fixture=scope_fixture.RequiredStateScopeTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root=self.fixture.root
        self.original=(self.root/"reference/form.html").read_bytes()
        (self.root/"product/form.html").write_bytes(self.original)
        manifest = self.fixture.manifest
        basis = manifest["cases"][0]
        manifest["cases"] = [dict(basis,id=label,state=label,max_changed_fraction=0.1) for label in LABELS]
        manifest["requirements"] = [{"id":PARENT,"states":[{"case":label,"kind":"screen"} for label in LABELS]}]
        manifest["control_contracts"] = []
        for label in LABELS:
            rows = self.controls(label)
            for row in rows:
                row.update(parent=PARENT,case=label,reference_sha256=sha256(self.original).hexdigest())
                row["id"] += "-" + label
                if "after_static" in row:
                    row["after_static"] = [name+"-"+label for name in row["after_static"]]
            manifest["control_contracts"].extend(rows)
        self.scope=self.fixture.compile()
        self.assertEqual([item["id"] for item in self.scope["items"]],[PARENT])

    def controls(self,label):
        rows=declarations()
        enter={"kind":"press","key":"Enter","target":"self"}
        space={"kind":"press","key":"Space","target":"self"}
        def text(selector,value):
            return {"kind":"observe","selector":selector,"property":"text","value":value}
        ready = label in ("can-complete","complete")
        start_score = 5 if ready else 0
        switched_score = 0 if ready else 5
        flows = (
            ("refresh","button",None,[enter,response("GET",status="reviewed"),text("#status","reviewed")]),
            ("add","button",None,[enter,text("#bonus-count","1")]),
            ("bonus","checkbox",ready,[space,text("#score",str(switched_score)),
                                          space,text("#score",str(start_score))]),
            ("memo","textbox","initial",[{"kind":"type","target":"self","text":"updated"},enter,
                                         response("PUT",memo="updated"),response("GET",memo="updated")]))
        for slot,(name,role,initial,steps) in enumerate(flows,6):
            spec=widget_workflow(name,role,slot,initial,steps,label=="complete")
            item={"id":name,"reference":spec,"target":dict(deepcopy(spec),position=slot+2)}
            if name=="refresh":
                item["after_static"]=rows[-1]["after_static"]
                rows[-1]=item
            else:
                rows.append(item)
        return rows

    def packet(self, request, case, side):
        rows=case["control_contracts"]
        sequence=[[r["id"],6] for r in rows[:3]]
        native=[widgets.ReviewedControlPackets.frame("Common "+str(n)).controls[0] for n in range(5)]
        boxes=[[n*10,0,9,20] for n in range(5)]
        samples=[]
        for offset,row in enumerate(rows,5):
            spec=row[side]
            sample=base_sample(row,side,sequence,offset)
            if spec["kind"] != "static":
                control = widgets.ReviewedControlPackets.frame(spec["name"]).controls[0]
                if spec["kind"]=="workflow":
                    workflow=spec["workflow"]
                    locked=workflow["disabled"]
                    control["role"]=spec["role"]
                    control["states"]["disabled"]=locked
                    sample.update(ax_role=spec["role"], tab_index=-1 if locked else 0, disabled=locked,
                                  focus_reached=not locked,plain_action=spec["role"]=="button")
                    control["capabilities"]["tab_index"]=sample["tab_index"]
                    if spec["role"]=="checkbox":
                        control["states"]["checked"]=workflow["initial"]
                    if spec["role"]!="button":
                        control["capabilities"].pop("button_action")
                        control["capabilities"]["input_kind"]=("checkbox" if spec["role"]=="checkbox" else "text")
                    binding=design_states._binding(request,PARENT,case["id"])
                    sample["activation"]=observed_workflow(binding,side,row)
                native.append(control)
                boxes.append(sample["bounds"])
            samples.append(sample)
        native += widgets.ReviewedControlPackets.frame("Unreviewed peer").controls
        boxes.append([125,0,9,20])
        return {"binding":design_states._binding(request,PARENT,case["id"]), "side":side,
                "input_sha256":request["entries"][case[side]],
                "payload":{"frame":wire_frame(native,boxes),"reviewed_controls":samples}}

    def score(self, change=None):
        with TemporaryDirectory() as spool:
            entries={f"{side}/form.html":sha256(self.original).hexdigest() for side in ("reference","product")}
            req={"requirements":self.scope["requirements"],"cases":self.scope["cases"], "entries":entries,
                 "snapshot":"a"*64,"contract":"b"*64,"nonce":"c"*64,"baseline_sha256":"d"*64,"evidence_root":spool}
            receipts=[]
            for case in self.scope["cases"]:
                reference=self.packet(req,case,"reference")
                current=self.packet(req,case,"target")
                if change:
                    change(case["id"],reference,current)
                receipts.append(design_states.record_state(req,PARENT,case["id"],reference=reference,current=current))
            rows=design_states.Batch(req).score({"cases":[{"id":PARENT,"status":"OBSERVED","states":receipts}]},[PARENT])
        parent=rows[PARENT]
        self.assertEqual(len(parent["state_results"]),4)
        return parent

    def test_all_four_states_score_in_one_parent(self):
        parent=self.score()
        self.assertEqual(parent["status"],"PASS",parent)
        for state in parent["state_results"]:
            self.assertEqual(state["strict_pixels"],{"changed":0,"compared":3000,"exact_match":True})
            self.assertTrue(state["controls_match"])

    def test_accepted_screen_records_strict_pixel_measurement_alongside_business_proof(self):
        def change(label,reference,target):
            if label=="pending":
                ink = bytes([255,0,0])*15 + bytes(3*135)
                raw = png._encoded([ink]*20,150,20,2)
                target["payload"]["frame"]["png"] = base64.b64encode(raw).decode()
        parent=self.score(change)
        self.assertEqual(parent["status"],"PASS",parent)
        state=parent["state_results"][0]
        self.assertEqual(state["threshold"]["observed"],0.1)
        self.assertEqual(state["strict_pixels"],{"changed":300,"compared":3000,"exact_match":False})

    def test_one_unrelated_control_difference_blocks_parent_even_at_zero_pixels(self):
        def change(label,reference,target):
            if label=="pending":
                target["payload"]["frame"]["controls"][-1]["name"]="Changed peer"
        parent=self.score(change)
        self.assertEqual(parent["status"],"FAIL")
        self.assertEqual([s["status"] for s in parent["state_results"]],["FAIL","PASS","PASS","PASS"])

    def test_absent_ordinal_evidence_in_one_state_cannot_pass_parent(self):
        def change(label,reference,target):
            if label=="can-complete":
                reference["payload"]["reviewed_controls"][0].pop("static_sequence")
        parent=self.score(change)
        self.assertEqual(parent["status"],"UNVERIFIED")
        self.assertEqual([s["status"] for s in parent["state_results"]],["PASS","PASS","UNVERIFIED","PASS"])

    def test_wrong_score_readback_or_post_completion_edit_each_block_one_required_state(self):
        for label,control in (("bonus-added","bonus"),("can-complete","memo"),("complete","memo"),
                              ("pending","refresh")):
            with self.subTest(label=label,control=control):
                def change(state,reference,target):
                    if state!=label:
                        return
                    row=next(r for r in target["payload"]["reviewed_controls"] if r["id"]==control+"-"+label)
                    events=row["activation"]["events"]
                    if label=="complete":
                        events[0]["write_count"]=1
                    elif control=="bonus":
                        events[1]["value"]="4"
                    else:
                        get=next(e for e in events if e.get("method")=="GET")
                        get["body"]=base64.b64encode(b'{"memo":"stale","status":"pending"}').decode()
                parent=self.score(change)
                self.assertEqual(parent["status"],"FAIL",parent)
                self.assertEqual([s["case"] for s in parent["state_results"] if s["status"]!="PASS"],[label])
                state=next(s for s in parent["state_results"] if s["case"]==label)
                self.assertTrue(state["strict_pixels"]["exact_match"])

    def test_replaying_one_response_on_two_correct_states_invalidates_both(self):
        def reuse_receipt(state,reference,target):
            if state in ("pending","bonus-added"):
                control=next(r for r in target["payload"]["reviewed_controls"] if r["id"]=="refresh-"+state)
                event=next(e for e in control["activation"]["events"] if e["kind"]=="response")
                event["receipt_sha256"]=inputs.digest("same receipt")
        parent=self.score(reuse_receipt)
        self.assertEqual(parent["status"],"UNVERIFIED")
        states=parent["state_results"]
        self.assertEqual([s["code"] for s in states[:2]],["STATE_RESPONSE_REPLAY"]*2)
        self.assertTrue(all(s["status"]=="PASS" for s in states[2:]))
