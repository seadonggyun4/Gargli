"""Run this fixture directly with an installed design-enabled wheel and python -I."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import gargli


RUNTIME = Path(gargli.__file__).resolve().parent.parent
PARENT = "business-records"
PROMPT = "Exclude the CMS skip link. Implement the business records as designed."
BOOTSTRAP = ("import sys;sys.path.insert(0,sys.argv.pop(1));"
             "from gargli.mcp import main;raise SystemExit(main())")

# Embedded so the operator's frozen checker is independent of other repository tests.
COLLECTOR = """
import hashlib, json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from gargli.design_browser import browser_session
from gargli.design_states import capture_screen, record_state

request = json.loads(Path(os.environ["GARGLI_DESIGN_STATE_REQUEST"]).read_bytes())
proofs = []
with browser_session() as browser:
    for case in request["cases"]:
        sides = {}
        for side in ("reference", "target"):
            ctx = browser.new_context(viewport=case["viewport"], device_scale_factor=1)
            try:
                page = ctx.new_page()
                entry = Path(request["source_root"]) / case[side]
                page.goto(entry.as_uri())
                digest = hashlib.sha256(entry.read_bytes()).hexdigest()
                sides[side] = capture_screen(request, "business-records", case["id"], side, page,
                                             input_sha256=digest,
                                             reset_state=lambda p: p.keyboard.press("Escape"))
            except ValueError as exc:
                if (case["id"] != "covered" or side != "target" or
                        "host intercepts input in the retained area" not in str(exc)):
                    raise
                # An obstructed view has no valid screen receipt.
            finally:
                ctx.close()
        if set(sides) == {"reference", "target"}:
            proofs.append(record_state(request, "business-records", case["id"],
                                       reference=sides["reference"], current=sides["target"]))
print(json.dumps({"cases":[{"id":"business-records","status":"OBSERVED","states":proofs}]}))
"""


def document(mode):
    skip_top = "8px" if mode == "covered" else "-40px"
    style = """
*{box-sizing:border-box}body{margin:0}main{height:128px;width:620px;padding:4px;background:white}
#skip{position:fixed;left:0;z-index:3;width:96px;height:24px;background:#eef;transition:all .5s}
.marker{appearance:none;display:inline-block;vertical-align:top;width:90px;height:24px;
  border:0;border-radius:0;padding:0;color:#111;background:#eee;font:14px/24px Arial;text-align:center}
"""
    markers = []
    for index, label in (("a", "A"), ("b", "B")):
        if mode == "reference":
            markers.append(f'<span id="record-{index}" class="marker">Record {label}</span>')
        else:
            markers.append(f'<button type="button" class="marker" id="record-{index}" '
                           f'aria-label="Save record {label}">Record {label}</button>')
    script = ""
    if mode != "reference":
        second = "A" if mode == "wrong" else "B"
        script = """
<script>
  const out = document.querySelector('#saved');
  function save(value) {
    sessionStorage.setItem('record', value);
    out.hidden = false;
    out.textContent = 'Saved ' + sessionStorage.getItem('record');
  }
  document.querySelector('#record-a').onclick = () => save('A');
  document.querySelector('#record-b').onclick = () => save('SECOND_VALUE');
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      sessionStorage.removeItem('record');
      out.textContent = ''; out.hidden = true; document.activeElement.blur();
    }
  });
</script>""".replace("SECOND_VALUE", second)
    preceding = "".join(f'<button type="button">Item {i}</button>' for i in range(1, 6))
    return (f'<!doctype html><meta charset="utf-8"><style>{style}#skip{{top:{skip_top}}}</style>'
            f'<a id="skip" href="#business">Skip link</a><main id="business">{preceding}'
            f'{"".join(markers)}<output id="saved" hidden></output></main>{script}')


@unittest.skipUnless(importlib.util.find_spec("playwright"), "requires the Chromium design extra")
class WorkflowBoundaryFlow(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        for folder in ("reference","product","checks"):
            (self.root / folder).mkdir()
        (self.root / "reference/original.html").write_text(document("reference"), encoding="utf-8")
        (self.root / "reference/brief.txt").write_text(PROMPT, encoding="utf-8")
        for mode in ("healthy","covered","wrong"):
            (self.root / f"product/{mode}.html").write_text(document(mode), encoding="utf-8")
        (self.root / "checks/collect.py").write_text(COLLECTOR, encoding="utf-8")
        self.path = self.root / "gargli.json"

    def configure(self, task, modes):
        original = self.root / "reference/original.html"
        source_sha = hashlib.sha256(original.read_bytes()).hexdigest()
        manifest = {"regions":[{"id":"body","label":"Business records","aliases":[]},
                               {"id":"host","label":"CMS skip link","aliases":[],
                                "reference_selector":"#skip","target_selector":"#skip"}],
                    "cases":[], "requirements":[{"id":PARENT,"states":[]}], "control_contracts":[]}
        for mode in modes:
            manifest["cases"].append({
                "id":mode,"state":mode,"region":"body","reference":"reference/original.html",
                "target":f"product/{mode}.html","reference_selector":"body","target_selector":"body",
                "viewport":{"width":1280,"height":800},"geometry_tolerance_px":0,"max_changed_fraction":0,
                "content_surface":{"reference_selector":"main","target_selector":"main","preserve_regions":["host"]}})
            manifest["requirements"][0]["states"].append({"case":mode,"kind":"screen"})
            for letter, position, key in (("A",6,"Enter"),("B",7,"Space")):
                selector = "#record-" + letter.lower()
                common = {"selector":selector,"visible_text":"Record " + letter}
                manifest["control_contracts"].append({
                    "id":mode+"-"+letter.lower(),"parent":PARENT,"case":mode,"reference_sha256":source_sha,
                    "reference":{**common,"position":6,"role":"static","name":"","kind":"static"},
                    "target":{**common,"position":position,"role":"button","name":"Save record "+letter,
                              "kind":"activate","key":key,"outcome":{"selector":"#saved","before":None,
                                                                   "after":"Saved "+letter}}})
        manifest["cases"].append({"id":"host-source","region":"host","reference":"reference/original.html",
                                  "target":"product/healthy.html","reference_selector":"#skip",
                                  "target_selector":"#skip","viewport":{"width":1280,"height":800}})
        (self.root / "reference/manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        config = {"root":".","task":task,"environment":"local","project_scope":"ui","baseline":["reference","checks"],
                  "target":["product"],"design":{"request":"reference/brief.txt","manifest":"reference/manifest.json",
                                                "state_checker":"reviewed"},
                  "checkers":{"reviewed":{"version":"1","format":"cases-json","target_mode":"local-process",
                                         "timeout_seconds":120,"argv":[sys.executable,"-I","-B","checks/collect.py",
                                                                      str(RUNTIME)]}}}
        self.path.write_text(json.dumps(config), encoding="utf-8")

    def call(self, name, arguments):
        packets = [{"jsonrpc":"2.0","id":1,"method":"initialize",
                    "params":{"protocolVersion":"2025-11-25","capabilities":{},
                              "clientInfo":{"name":"workflow-boundary-fixture","version":"1"}}},
                   {"jsonrpc":"2.0","method":"notifications/initialized"},
                   {"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":name,"arguments":arguments}}]
        result = subprocess.run([sys.executable,"-I","-B","-c",BOOTSTRAP,str(RUNTIME),"--config",str(self.path)],
                                input="".join(json.dumps(p)+"\n" for p in packets), text=True,
                                capture_output=True, cwd=self.root, timeout=180, check=True)
        initialized, reply = [json.loads(line)["result"] for line in result.stdout.splitlines()]
        self.assertEqual(initialized["serverInfo"]["name"], "gargli")
        self.assertFalse(reply["isError"], reply)
        return reply["structuredContent"]

    def submit(self, task, modes):
        self.configure(task, modes)
        registration = self.call("gargli_register",{"checklist":{"request":PROMPT,"include":["Business records"],
                                                                "exclude":["CMS skip link"],"items":[]}})
        self.assertEqual(registration["items"], 1)
        self.assertEqual(registration["design_scope"]["required_items"], [PARENT])
        snapshot = self.call("gargli_status",{})["snapshot"]
        run = self.call("gargli_submit",{"request_id":task,"contract":registration["contract"],"snapshot":snapshot})
        self.assertEqual(self.call("gargli_status",{"run_id":run["run_id"]})["result"], run["result"])
        row, = run["result"]["items"]
        self.assertEqual(row["id"], PARENT)
        return snapshot, run, row

    def test_same_product_keeps_two_saved_outcomes_and_actual_host_obstruction_distinct(self):
        first_snapshot, healthy, row = self.submit("both-saves", ["healthy"])
        self.assertEqual((healthy["current_verdict"],row["status"]), ("PASSED","PASS"), row)
        state, = row["state_results"]
        self.assertEqual((state["changed_pixels"],state["controls_match"]), (0,True))
        self.assertEqual(state["reviewed_controls"],[
            {"id":"healthy-"+letter,"status":"PASS","differences":{}} for letter in ("a","b")])

        snapshot, mixed, row = self.submit("both-boundaries", ["healthy","covered","wrong"])
        self.assertEqual(snapshot, first_snapshot)
        self.assertEqual((mixed["current_verdict"],row["status"]), ("UNVERIFIED","UNVERIFIED"), row)
        states = {state["case"]:state for state in row["state_results"]}
        self.assertEqual({case:s["status"] for case,s in states.items()},
                         {"healthy":"PASS","covered":"UNVERIFIED","wrong":"FAIL"}, row)
        self.assertEqual(states["covered"]["code"],"STATE_NOT_REPORTED")
        self.assertEqual(states["wrong"]["changed_pixels"],0)
        self.assertEqual(states["wrong"]["reviewed_controls"],[
            {"id":"wrong-a","status":"PASS","differences":{}},
            {"id":"wrong-b","status":"FAIL","differences":{"target":["action_outcome"]}}])


if __name__ == "__main__":
    unittest.main()
