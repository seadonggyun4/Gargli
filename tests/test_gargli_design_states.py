"""Core-owned local verdicts for frozen required states and untrusted receipt fields."""
import base64
import json
import struct
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from gargli import design_browser, design_external, design_states as states, inputs
from test_gargli_browser import png, png_chunk


def pdf(*, pages=1, shape="595.28 841.89", color="0"):
    """Small valid PDF with independent per-page boxes and filled vector content."""
    page_ids = [3 + i*2 for i in range(pages)]
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               f"<< /Type /Pages /Count {pages} /Kids [{' '.join(f'{n} 0 R' for n in page_ids)}] >>".encode()]
    for i in page_ids:
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {shape}] /Contents {i+1} 0 R >>".encode())
        stream = f"{color} g 0 0 20 20 re f".encode()
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode()+stream+b"\nendstream")
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects,1):
        offsets.append(len(data))
        data.extend(f"{i} 0 obj\n".encode()+obj+b"\nendobj\n")
    start = len(data)
    data.extend(f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        data.extend(f"{offset:010} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    return bytes(data)


class RequiredStates(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("ref.html","app.html"):
            (self.root / name).write_text(name)
        self.cases = [{"id":s,"region":"main","state":s,"reference":"ref.html","target":"app.html",
                       "viewport":{"width":160,"height":120},"max_changed_fraction":0,"geometry_tolerance_px":0}
                      for s in ("closed","open")]
        self.states = [{"case":c["id"],"kind":"screen"} for c in self.cases]
        self.group = "equipment"

    def start(self):
        baseline = inputs.inventory(self.root, ["ref.html"])
        snapshot = inputs.inventory(self.root, ["app.html"])
        ctx = states.invocation(self.root, ["ref.html"], ["app.html"], baseline, snapshot, "a"*64,
                                [{"id":self.group,"states":self.states}], self.cases)
        path, self.batch = ctx.__enter__()
        self.addCleanup(ctx.__exit__,None,None,None)
        self.request = json.loads(path.read_bytes())

    def frame(self, rgb=b"abc"):
        observed = design_browser._Observation(
            {"x":0,"y":0,"width":4,"height":2}, None, [], {"x":0,"y":0},
            {"scrollWidth":4,"scrollHeight":2},False,{},True,[],png_bytes=png(rgb),position_space="document")
        return design_external._encode(observed)

    def packet(self, child, current=None, *, trace=None):
        sides = []
        for side, frame in (("reference",self.frame()),("target",current or self.frame())):
            source = self.cases[0][side]
            payload = {"frame":frame}
            if trace is not None:
                payload.update(trace=trace[0 if side == "reference" else 1], final_frame=frame)
            sides.append(states._envelope(self.request,self.group,child,side,self.request["entries"][source],payload))
        return states.record_state(self.request,self.group,child,reference=sides[0],current=sides[1])

    def row(self, *proofs):
        return {"id":self.group, "status":"OBSERVED", "states":list(proofs)}

    def score(self,*rows):
        return self.batch.score({"cases":list(rows)},[self.group])[self.group]

    def rewrite(self, proof, mutate):
        path = Path(self.request["evidence_root"]) / (inputs.digest([self.group,proof["case"]])+".json")
        data = json.loads(path.read_bytes())
        mutate(data)
        path.write_bytes(states._json(data))
        proof["packet_sha256"] = states._sha(path.read_bytes())

    def test_all_observed_one_official_parent(self):
        self.start()
        outcome = self.score(self.row(self.packet("closed"),self.packet("open")))
        self.assertEqual(outcome["status"],"PASS")
        self.assertEqual([v["case"] for v in outcome["state_results"]],["closed","open"])
        self.assertNotIn("app.html",json.dumps(outcome))
        self.assertNotIn(self.request["nonce"],json.dumps(outcome))

    def test_missing_retains_measured_failure_then_complete_still_fails(self):
        self.start()
        closed = self.packet("closed",self.frame(b"XYZ"))
        observed = self.score(self.row(closed))
        self.assertEqual(observed["status"],"UNVERIFIED")
        self.assertEqual([s["status"] for s in observed["state_results"]],["FAIL","UNVERIFIED"])
        outcome = self.score(self.row(closed,self.packet("open")))
        self.assertEqual(outcome["status"],"FAIL")
        self.assertEqual(outcome["state_results"][0]["changed_pixels"],8)
        self.assertEqual(observed["state_results"][1]["code"], "STATE_NOT_REPORTED")

    def test_duplicate_unknown_status_and_unbound_stdout(self):
        self.start()
        a,b = self.packet("closed"), self.packet("open")
        for row in (self.row(a,b,b), self.row(a,b,{"case":"foreign"}),
                    {**self.row(a,b),"status":"PASS"}, self.row({"case":"closed","status":"PASS"},b)):
            with self.subTest(row=list(row)):
                self.assertEqual(self.score(row)["status"],"UNVERIFIED")
        self.assertEqual(self.score(self.row(a,b),self.row(a,b))["status"],"UNVERIFIED")
        self.assertEqual(self.score(self.row(a,b,b))["state_results"][1]["code"], "STATE_DUPLICATE")

    def test_wrong_snapshot_nonce_input_state_side_or_packet(self):
        for field in ("nonce","snapshot","contract","case_sha256","case_id","kind","state","parent_id","baseline_sha256",
                      "input_sha256","side","packet","geometry","raster"):
            with self.subTest(field=field):
                self.start()
                a,b = self.packet("closed"),self.packet("open")
                if field == "packet":
                    a["packet_sha256"] = "0"*64
                elif field in ("geometry","raster"):
                    key = "png" if field == "raster" else "box"
                    self.rewrite(a,lambda p:p["current"]["payload"]["frame"].update({key:"unobserved"}))
                elif field in ("input_sha256","side"):
                    self.rewrite(a,lambda p:p["reference"].update({field:"c"*64}))
                else:
                    self.rewrite(a,lambda p:p["current"]["binding"].update({field:"b"*64}))
                result = self.score(self.row(a,b))
                self.assertEqual(result["status"],"UNVERIFIED")
                self.assertEqual(result["state_results"][1]["status"],"PASS")
                if field not in ("packet","geometry","raster"):
                    self.assertEqual(result["state_results"][0]["code"], "STATE_BINDING_MISMATCH")

    def test_reused_packet_with_new_nonce_remains_unverified(self):
        self.start()
        a = self.packet("closed")
        packet_name = inputs.digest([self.group,"closed"])+".json"
        old = (Path(self.request["evidence_root"])/packet_name).read_bytes()
        self.start()
        (Path(self.request["evidence_root"])/packet_name).write_bytes(old)
        self.assertEqual(self.score(self.row(a,self.packet("open")))["status"],"UNVERIFIED")

    def test_keyboard_requires_frozen_keys_and_observed_transitions(self):
        before = {"focus":"a"*64,"outcome":"0"*64}
        after = {"focus":"b"*64,"outcome":"1"*64}
        step = [{"key":"Tab","before":before,"after":after}]
        for target, expected in ((step,"PASS"),([{**step[0],"after":before}],"FAIL"),([],"UNVERIFIED"),
                                 ([{**step[0],"key":"Enter"}],"UNVERIFIED")):
            with self.subTest(expected=expected):
                self.states[0]["kind"]="keyboard"
                self.start()
                result = self.score(self.row(self.packet("closed",trace=(step,target)),self.packet("open")))
                self.assertEqual(result["status"],expected)

    @unittest.skipUnless(shutil.which("pdfinfo") and shutil.which("pdftoppm"),"Poppler is optional")
    def test_original_pdf_all_pages_remeasured(self):
        good = pdf(pages=2)
        for reference,current,expected in ((good,good,"PASS"),(good,pdf(pages=2,color="1"),"FAIL"),
                                           (good,pdf(),"FAIL"),(good,pdf(pages=2,shape="612 792"),"FAIL"),
                                           (pdf(shape="612 792"),good,"UNVERIFIED"),(good,b"%PDF-invalid","UNVERIFIED")):
            with self.subTest(expected=expected):
                self.states[0]["kind"]="a4"
                self.start()
                a,b = [states.pdf_observation(self.request,self.group,"closed",side,data,
                                               input_sha256=self.request["entries"][self.cases[0][side]])
                       for side,data in (("reference",reference),("target",current))]
                proof = states.record_state(self.request,self.group,"closed",reference=a,current=b)
                result = self.score(self.row(proof,self.packet("open")))
                self.assertEqual(result["status"],expected,result)
                if expected == "PASS":
                    self.assertEqual(len(result["state_results"][0]["pages"]),2)

    def test_only_reviewed_staged_or_site_relative_entry_aliases(self):
        self.start()
        stage = Path(self.request["source_root"])
        case = self.cases[0]
        with self.assertRaises(ValueError):
            states._route_aliases(self.request, case, "reference", self.root.joinpath("ref.html").as_uri())
        aliases = states._route_aliases(self.request, case, "reference", stage.joinpath("ref.html").as_uri())
        self.assertEqual(aliases, {stage.joinpath("ref.html").as_uri():"ref.html"})
        aliases = states._route_aliases(self.request, case, "target", "http://localhost:8132/site/app.html?no=2")
        self.assertEqual(aliases, {"http://localhost:8132/site/app.html":"ref.html"})

    def test_one_pixel_needs_independent_repeat_and_never_silently_passes(self):
        # Four-by-two canvas, one stable differing pixel in its bottom row.
        one_changed = self.frame()
        from gargli.png import _encoded
        one_changed["png"] = base64.b64encode(_encoded([b"abc"*4,b"abc"*3+b"XYZ"],4,2,2)).decode()
        for repeat, expected in ((None,"UNVERIFIED"),(one_changed,"FAIL"),(self.frame(),"UNVERIFIED")):
            with self.subTest(expected=expected):
                self.start()
                def side(name,frame):
                    entry = self.cases[0][name]
                    return states._envelope(self.request,self.group,"closed",name,self.request["entries"][entry],
                                            {"frame":frame})
                pair = ({"repeat_reference":side("reference",self.frame()),"repeat_current":side("target",repeat)}
                        if repeat is not None else {})
                proof = states.record_state(self.request,self.group,"closed",reference=side("reference",self.frame()),
                                            current=side("target",one_changed),**pair)
                self.assertEqual(self.score(self.row(proof,self.packet("open")))["status"],expected)

    def test_deflate_error_is_isolated_to_affected_state(self):
        self.start()
        a,b = self.packet("closed"),self.packet("open")
        malformed = (b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR",struct.pack(">IIBBBBB",4,2,8,2,0,0,0))+
                     png_chunk(b"IDAT",b"broken compressed data")+png_chunk(b"IEND",b""))
        self.rewrite(a,lambda p:p["current"]["payload"]["frame"].update(png=base64.b64encode(malformed).decode()))
        self.assertEqual([r["status"] for r in self.score(self.row(a,b))["state_results"]],["UNVERIFIED","PASS"])

    def test_101_children_remain_14_official_visual_rows(self):
        groups, cases = [], []
        for parent in range(14):
            group = {"id":f"screen{parent}","states":[]}
            for n in range(8 if parent < 3 else 7):
                child = f"case{parent}-{n}"
                cases.append({**self.cases[0],"id":child,"state":f"state{n}"})
                group["states"].append({"case":child,"kind":"screen"})
            groups.append(group)
        with states.invocation(self.root,["ref.html"],["app.html"],inputs.inventory(self.root,["ref.html"]),
                               inputs.inventory(self.root,["app.html"]),"b"*64,groups,cases) as (path,self.batch):
            self.request = json.loads(path.read_bytes())
            rows = []
            for group in groups:
                self.group = group["id"]
                rows.append(self.row(*(self.packet(x["case"]) for x in group["states"])))
            results = self.batch.score({"cases":rows},[g["id"] for g in groups])
            self.assertEqual(len(results),14)
            self.assertEqual(sum(len(g["state_results"]) for g in results.values()),101)
            self.assertTrue(all(g["status"] == "PASS" for g in results.values()))
