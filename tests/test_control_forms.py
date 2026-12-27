"""Independent scoring of operator-selected form slots and their ordered, typed observations."""
from copy import deepcopy
from types import SimpleNamespace
import unittest

from gargli import control_forms as forms


def field(key, position, role="textbox", *, disabled=False):
    typed = role in ("textbox", "spinbutton", "combobox")
    return {"id": key, "selector": "#"+key, "position": position, "role": role,
            "name": key, "visible_text": "" if typed else key, "placeholder": None,
            "value": "1" if typed else None, "disabled": disabled, "tabbable": not disabled,
            "pressed": None, "parent": None}


def step(control, action, before, after, **kwargs):
    return {"control": control, "action": action, **kwargs, "expect": [
        {"selector": "#ordered", "property": "texts", "before": before, "after": after}]}


def example():
    a = field("edit", 1)
    a.update(name="", placeholder="Value")
    toggle = field("choice", 2, "button")
    toggle.update(tabbable=False)
    remove = field("remove", 3, "link")
    remove.update(parent="choice", tabbable=False)
    ref = {"controls": [a, toggle, remove], "steps": [
        step("edit", "fill", ["1"], ["2"], text="2"),
        step("choice", "click", ["2"], ["2", "chosen"]),
        step("remove", "click", ["2","chosen"], [])]}
    target = deepcopy(ref)
    target["controls"][0].update(role="spinbutton", placeholder=None, name="Numeric value")
    target["controls"][1].update(role="toggleButton", pressed=False, tabbable=True)
    target["controls"][2].update(role="button", parent=None, sibling="choice", tabbable=True)
    target["steps"][1].update(action="press", key="Space")
    target["steps"][2].update(action="press", key="Enter")
    return {"parent": "settings", "case": "edit-panel", "id": "options-form",
            "reference_sha256": "9"*64, "reference": ref, "target": target}


BINDING = {"nonce": "e"*64, "contract": "c"*64, "snapshot": "a"*64,
           "parent_id": "settings", "case_id": "edit-panel"}


def capture_fixture(row, side):
    """Assemble the observer packet and independent native frame used to re-score it."""
    spec = row[side]
    samples, records, boxes = [], [], []
    for node in spec["controls"]:
        box = [node["position"]*5, 10, 22, 12]
        samples.append({k: node[k] for k in ("id","position","role","disabled","tabbable","pressed","parent")})
        if "sibling" in node:
            samples[-1]["sibling"] = node["sibling"]
        samples[-1].update({k+"_sha256": forms.value_digest(node[k]) for k in
                            ("name", "visible_text", "placeholder", "value")})
        samples[-1]["bounds"] = box
        records.append({"role": node["role"], "name": node["name"], "states": {
            "pressed": node["pressed"], "disabled": node["disabled"], "exposed": True}})
        boxes.append(box)
    steps = [{"control": s["control"], "action": s["action"], "key": s.get("key"),
              "text_sha256": forms.value_digest(s["text"]) if s["action"]=="fill" else None,
              "trusted": True, "at_control": True, "focused": s["action"] != "click",
              "before": [forms.value_digest(w["before"]) for w in s["expect"]],
              "after": [forms.value_digest(w["after"]) for w in s["expect"]]} for s in spec["steps"]]
    return ({"id": row["id"], "binding_sha256": forms.binding_digest(row, side, BINDING),
             "controls": samples, "tab_order":spec.get("tab_order",[c["id"] for c in samples if c["tabbable"]]),
             "steps": steps}, SimpleNamespace(controls=records, control_boxes=boxes))


class FormContracts(unittest.TestCase):
    def test_two_independently_measured_sides_preserve_exact_field_and_pair(self):
        doc = example()
        forms.validate(doc)
        for side in ("reference", "target"):
            sample, frame = capture_fixture(doc, side)
            self.assertEqual(forms.score(doc, side, sample, frame, BINDING), [])

    def test_rejects_unreviewed_missing_or_replayed_evidence(self):
        doc = example()
        for invalid in ("slot-missing", "step-missing", "foreign-side", "stale", "wrong-frame", "duplicate",
                        "no-after", "unobservable", "orders"):
            with self.subTest(invalid=invalid):
                sample, frame = capture_fixture(doc, "target")
                if invalid=="slot-missing": sample["controls"].pop()
                if invalid=="step-missing": sample["steps"].pop()
                if invalid=="foreign-side": sample["binding_sha256"] = forms.binding_digest(doc,"reference",BINDING)
                if invalid=="stale": sample["binding_sha256"] = forms.binding_digest(doc,"target",dict(BINDING,nonce="f"*64))
                if invalid=="wrong-frame": frame.controls[1]["role"] = "button"
                if invalid=="duplicate": sample["controls"][1]["position"] = 1
                if invalid=="no-after": sample["steps"][0]["after"] = None
                if invalid=="unobservable": sample["steps"][0]["before"] = []
                if invalid=="orders": sample["steps"].reverse()
                with self.assertRaises(ValueError):
                    forms.score(doc, "target", sample, frame, BINDING)

    def test_proved_differences_return_actionable_failures_instead_of_coverage(self):
        doc=example()
        for defect,reason in (("role","edit.role"),("value","edit.value"),("label","edit.visible_text"),
                              ("tab","choice.tabbable"),("order","edit.position"),("sibling","remove.sibling"),
                              ("effect","step-1.after-1"),("trusted","step-1.input_target"),
                              ("keyboard","step-2.key"),("focus","step-1.keyboard_focus"),("input","step-1.typed_text")):
            sample,frame=capture_fixture(doc,"target")
            if defect in ("role","value","label","tab","order","sibling"):
                sample["steps"]=[]
                if defect=="role":
                    sample["controls"][0]["role"]="textbox"
                    frame.controls[0]["role"]="textbox"
                if defect=="label": sample["controls"][0]["visible_text_sha256"]=forms.value_digest("Other")
                if defect=="value": sample["controls"][0]["value_sha256"]=forms.value_digest("2")
                if defect=="tab":
                    sample["controls"][1]["tabbable"]=False
                    sample["tab_order"].remove("choice")
                if defect=="sibling": sample["controls"][2]["sibling"]=None
                if defect=="order":
                    frame.controls[0],frame.controls[1]=frame.controls[1],frame.controls[0]
                    frame.control_boxes[0],frame.control_boxes[1]=frame.control_boxes[1],frame.control_boxes[0]
                    sample["controls"][0]["position"],sample["controls"][1]["position"]=2,1
            else:
                n=2 if defect=="keyboard" else 1
                sample["steps"]=sample["steps"][:n]
                last=sample["steps"][-1]
                if defect=="effect": last["after"]=[forms.value_digest(["wrong"])]
                if defect=="trusted": last["trusted"]=False
                if defect=="focus": last["focused"]=False
                if defect=="keyboard": last["key"]="Enter"
                if defect=="input": last["text_sha256"]=forms.value_digest("3")
            with self.subTest(defect=defect):
                self.assertIn(reason, forms.score(doc,"target",sample,frame,BINDING))

    def test_measured_wrong_precondition_can_stop_before_input(self):
        doc=example()
        sample,frame=capture_fixture(doc,"target")
        first=sample["steps"][0]
        first.update(before=[forms.value_digest([])],after=None,key=None,text_sha256=None,
                     trusted=False,at_control=False,focused=False)
        sample["steps"]=[first]
        self.assertEqual(forms.score(doc,"target",sample,frame,BINDING),["step-1.before-1"])
        first["before"]=[forms.value_digest(["1"])]
        with self.assertRaises(ValueError):
            forms.score(doc,"target",sample,frame,BINDING)

    def test_allowed_role_profiles_still_require_their_own_frozen_values(self):
        for src,dst in (("textbox","textbox"),("textbox","spinbutton"),("textbox","combobox"),("combobox","combobox")):
            doc=example()
            doc["reference"]["controls"][0]["role"]=src
            doc["target"]["controls"][0]["role"]=dst
            forms.validate(doc)
        mutations = ("field-to-button", "missing-parent", "input-only-click", "reordered-logical-ids",
                     "duplicate-selector", "no-changing-outcome", "bad-state", "no-sibling")
        for reason in mutations:
            doc=example()
            ctl,steps=doc["target"]["controls"],doc["target"]["steps"]
            if reason=="field-to-button": ctl[0]["role"]="button"
            if reason=="missing-parent": doc["reference"]["controls"][2]["parent"]="absent"
            if reason=="input-only-click": steps[2].update(action="click");del steps[2]["key"]
            if reason=="reordered-logical-ids": ctl.reverse()
            if reason=="duplicate-selector": ctl[0]["selector"]=ctl[1]["selector"]
            if reason=="no-changing-outcome": steps[1]["expect"][0]["after"]=steps[1]["expect"][0]["before"]
            if reason=="bad-state": steps[2]["expect"][0]["property"]="arbitrary"
            if reason=="no-sibling": del ctl[2]["sibling"]
            with self.subTest(reason=reason),self.assertRaises(ValueError):
                forms.validate(doc)

    def test_28_controls_including_26_tab_stops_and_refusal_at_caps(self):
        doc=example()
        for size,ok in ((28,True),(48,True),(49,False)):
            spec={"controls":[field(f"f{i}",i+1,disabled=i>=size-2) for i in range(size)],
                  "steps":[step(f"f{i}","fill",[str(i)],[str(i+1)],text=str(i+1)) for i in range(size-2)]}
            doc.update(reference=deepcopy(spec),target=deepcopy(spec))
            if ok:
                forms.validate(doc)
                sample,frame=capture_fixture(doc,"target")
                self.assertEqual(sum(x["tabbable"] for x in sample["controls"]),size-2)
                self.assertEqual(forms.score(doc,"target",sample,frame,BINDING),[])
            else:
                with self.assertRaises(ValueError):
                    forms.validate(doc)
        doc=example()
        for side in ("target","reference"):
            steps=doc[side]["steps"]
            steps.extend(deepcopy(steps[0]) for _ in range(64-len(steps)))
        forms.validate(doc)
        doc["target"]["steps"].append(deepcopy(doc["target"]["steps"][0]))
        with self.assertRaises(ValueError):
            forms.validate(doc)

    def test_dom_order_does_not_stand_in_for_the_registered_tab_order(self):
        doc=example()
        doc["target"]["tab_order"]=["remove","choice","edit"]
        forms.validate(doc)
        sample,frame=capture_fixture(doc,"target")
        self.assertEqual(forms.score(doc,"target",sample,frame,BINDING),[])
        # All widgets are still reachable and keep all native ordinals and bounds.
        sample.update(tab_order=["edit","choice","remove"],steps=[])
        self.assertEqual(forms.score(doc,"target",sample,frame,BINDING),["tab_order"])
        for packet in (["choice"],["choice","choice","edit"],["choice","remove","other"]):
            sample["tab_order"]=packet
            with self.subTest(packet=packet),self.assertRaises(ValueError):
                forms.score(doc,"target",sample,frame,BINDING)
        for plan in (["remove"],["remove","remove","edit"],["edit","another","choice"]):
            doc["target"]["tab_order"]=plan
            with self.subTest(plan=plan),self.assertRaises(ValueError):
                forms.validate(doc)
