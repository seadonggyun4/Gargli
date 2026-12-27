"""Keep ordinary feature, unreviewed controls, keyboard outcomes and original pixels in one submission."""
import hashlib
import importlib.util
import json
import unittest

import test_reviewed_control_flow as reviewed


def html(target, *, broken=False, pixels=False, wrong_name=False):
    attributes = ' aria-label="Group name"' if target else ''
    if wrong_name:
        attributes = ' aria-label="Name of a different field"'
    return """<!doctype html><meta charset=utf-8><style>
body{margin:0}main{padding:12px;background:white;color:black}label,input,button{font:14px sans-serif}
#marker{height:8px;width:40px;background:COLOR}</style>
<main><input id=name placeholder="Name" value="First"ATTR>
<button id=add type=button>Add</button><ol id=rows><li>First</li></ol>
<button id=switch type=button onclick="document.getElementById('details').hidden=false">Details</button>
<section id=details hidden><h1>Details</h1></section><div id=marker></div></main>
<script>document.getElementById('add').onclick=()=>{let row=document.createElement('li');
row.textContent=VALUE;document.getElementById('rows').append(row)};</script>
""".replace("COLOR", "#003366" if not pixels else "#cc0033").replace(
        "ATTR", attributes).replace("VALUE", "'wrong'" if broken else "document.getElementById('name').value")


def side(name):
    field = {"id":"field", "selector":"#name", "position":1, "role":"textbox",
             "name":name,"visible_text":"","placeholder":"Name","value":"First","disabled":False,
             "tabbable":True,"pressed":None,"parent":None}
    button = {"id":"add", "selector":"#add", "position":2, "role":"button",
              "name":"Add","visible_text":"Add","placeholder":None,"value":None,"disabled":False,
              "tabbable":True,"pressed":None,"parent":None}
    return {"controls":[field,button],"steps":[
        {"control":"field","action":"fill","text":"Second","expect":[
            {"selector":"#name","property":"value","before":"First","after":"Second"}]},
        {"control":"add","action":"press","key":"Enter","expect":[
            {"selector":"#rows li","property":"texts","before":["First"],"after":["First","Second"]}]}]}


@unittest.skipUnless(importlib.util.find_spec("playwright"), "requires Chromium")
class FormContractFlow(unittest.TestCase):
    def test_same_parent_preserves_feature_and_pixel_gate_across_repairs(self):
        fixture = reviewed.ReviewedControlFlow()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        f = fixture.f
        # The existing functional checker independently clicks the unrelated Details button.
        checker = f.root / "checks/feature.py"
        checker.write_text(checker.read_text().replace("name='Next', exact=True", "name='Details', exact=True"))
        fixture.ref.write_text(html(False))
        fixture.target.write_text(html(True, broken=True))
        f.manifest.pop("control_contracts", None)
        f.manifest["form_contracts"] = [{"id":"edit", "parent":"screen", "case":"initial",
                "reference_sha256":hashlib.sha256(fixture.ref.read_bytes()).hexdigest(),
                "reference":side("Name"), "target":side("Group name")}]
        fixture.save()
        registered = fixture.stdio("gargli_register", {"checklist":f.checklist})
        self.assertEqual(registered["items"],2)
        def result(request_id):
            status=fixture.stdio("gargli_status",{})
            self.assertIsNone(status["issue"], status)
            self.assertIsInstance(status["snapshot"], str, status)
            receipt=fixture.stdio("gargli_submit",{"request_id":request_id,"contract":registered["contract"],
                "snapshot":status["snapshot"]})
            self.assertEqual(receipt["result"],fixture.stdio("gargli_status",{"run_id":receipt["run_id"]})["result"])
            rows={row["id"]:row for row in receipt["result"]["items"]}
            self.assertEqual(rows["feature"]["status"],"PASS")
            return rows["screen"]["state_results"][0]

        broken = result("wrong-added-row")
        self.assertEqual((broken["status"],broken.get("changed_pixels")),("FAIL",0),broken)
        fixture.target.write_text(html(True, pixels=True))
        different = result("wrong-colour")
        self.assertEqual(different["status"],"FAIL",different)
        self.assertGreater(different["changed_pixels"],0)
        fixture.target.write_text(html(True))
        good = result("correct-key-and-screen")
        self.assertEqual((good["status"],good["changed_pixels"]),("PASS",0),good)
