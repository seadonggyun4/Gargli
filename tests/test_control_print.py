"""Exercise the native print artifact scorer and its one-use local output boundary."""
import base64
from contextlib import contextmanager
from hashlib import sha256
from importlib.util import find_spec
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gargli import control_print as printing
from gargli import design_states


def pdf(values, size="595.276 841.89", *, graphics=b""):
    """Independent synthetic PDF with a labeled text stream on each physical page."""
    objects = [b""] * (3 + 2 * len(values))
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    kids = " ".join(f"{4+2*i} 0 R" for i in range(len(values)))
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(values)} >>".encode()
    objects[2] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    for i, label in enumerate(values):
        lines = label if isinstance(label,list) else [f"Record ID: {label}"]
        contents = bytearray()
        for row, line in enumerate(lines):
            text = line.replace("\\","\\\\").replace("(","\\(").replace(")","\\)")
            contents.extend(f"BT /F1 10 Tf 30 {640 - 20 * row} Td ({text}) Tj ET\n".encode())
        contents.extend(graphics)
        objects[3+2*i] = (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {size}] /Resources "
                f"<< /Font << /F1 3 0 R >> >> /Contents {5+2*i} 0 R >>").encode()
        objects[4+2*i] = f"<< /Length {len(contents)} >>\nstream\n".encode()+contents+b"endstream"
    raw = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i,entry in enumerate(objects,1):
        offsets.append(len(raw))
        raw.extend(f"{i} 0 obj\n".encode()+entry+b"\nendobj\n")
    xref=len(raw)
    raw.extend(f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        raw.extend(f"{offset:010d} 00000 n \n".encode())
    raw.extend(f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode())
    return bytes(raw)


class PrintStateReceipt(unittest.TestCase):
    def test_parent_retains_packet_and_refuses_a_reused_job_preview_or_save(self):
        # Isolate the receipt bookkeeping that runs after native screen/PDF
        # scoring. Each print has its own receipt *inside* the parent packet.
        tokens = ("job_id", "preview_target_sha256", "native_receipt_sha256")
        for reused in (None, *tokens):
            with self.subTest(reused=reused), TemporaryDirectory() as folder:
                cases = [{"id": name, "state": name, "reference": "r", "target": "t",
                          "control_contracts": [{"id": "print"}]} for name in ("first", "second")]
                request = {"requirements": [{"id": "P", "states": [
                    {"case": c["id"], "kind": "screen"} for c in cases]}],
                    "cases": cases, "entries": {"r": "a"*64, "t": "b"*64}, "nonce": "c"*64,
                    "baseline_sha256": "d"*64, "snapshot": "e"*64, "contract": "f"*64,
                    "evidence_root": folder}
                packets = []
                for case in cases:
                    envelopes = {}
                    for side, field in (("reference","r"), ("target","t")):
                        def value(key):
                            owner = "shared" if key == reused and side == "target" else (case["id"]+side)
                            return sha256((owner+key).encode()).hexdigest()
                        proof = {key: value(key) for key in tokens} | {"service_receipt_sha256":None}
                        envelopes[side] = {
                            "binding": design_states._binding(request,"P",case["id"]), "side": side,
                            "input_sha256": request["entries"][field], "payload": {"reviewed_controls": [
                                {"id":"print","activation":{"kind":"print_job","proof":proof}}]}}
                    packets.append(design_states.record_state(request,"P",case["id"],
                        reference=envelopes["reference"],current=envelopes["target"]))
                batch = design_states.Batch(request)
                with patch.object(design_states,"_screen_result",return_value={"status":"PASS"}):
                    result = batch.score({"cases":[{"id":"P","status":"OBSERVED","states":packets}]},["P"])["P"]
                if reused:
                    self.assertEqual(result["status"],"UNVERIFIED")
                    self.assertEqual([row["code"] for row in result["state_results"]],["STATE_RESPONSE_REPLAY"]*2)
                else:
                    self.assertEqual(result["status"],"PASS")
                    self.assertEqual([row["packet_sha256"] for row in result["state_results"]],
                                     [packet["packet_sha256"] for packet in packets])


@unittest.skipUnless(all(design_states._pdf_tool(tool) for tool in ("pdfinfo","pdftotext","pdftoppm")),
                     "requires Poppler's PDF inventory, text and raster tools")
class PrintEvidence(unittest.TestCase):
    def setUp(self):
        self.binding = {"kind":"screen","nonce":"1"*64,"snapshot":"2"*64,"parent_id":"PRINT",
                        "case_id":"review","contract":"3"*64,"baseline_sha256":"4"*64}
        self.outcome = {"kind":"print_job","identity_label":"Record ID","expected_ids":["SYN-A","SYN-B"]}

    def proof(self, raw, side):
        index = 0 if side=="reference" else 1
        return {"job_id":str(index+1)*48, "native_receipt_sha256":str(index+2)*64,
                "preview_target_sha256":str(index+3)*64,
                "pdf_sha256":sha256(raw).hexdigest(),"document_url_sha256":"c"*64,
                "service_receipt_sha256":None,
                "binding_sha256":printing._stamp(self.binding,side,"button",self.outcome),
                "pdf":base64.b64encode(raw).decode("ascii")}

    def verify(self, raw):
        return printing.verify(self.binding,"target","button",self.outcome,self.proof(raw,"target"))

    def test_recipient_order_count_and_size_measured_from_every_page(self):
        self.assertEqual(self.verify(pdf(["SYN-A","SYN-B"])), [])
        self.assertEqual(self.verify(pdf(["SYN-B","SYN-A"])), ["print_record_order"])
        self.assertEqual(self.verify(pdf(["SYN-A"])), ["print_page_count","print_record_order"])
        self.assertEqual(self.verify(pdf(["SYN-A","SYN-B"],"612 792")), ["print_page_size"])
        self.outcome["expected_ids"]=["SYN-A"]
        self.assertEqual(self.verify(pdf(["SYN-B"])),["print_record_order"])
        with self.assertRaises(ValueError):
            self.verify(pdf(["SYN-A SYN-B"]))

    def test_literal_form_identity_distinguishes_observed_defects_and_missing_proof(self):
        template = {"title":"[Form.+]","label":"ID?","separator":"|","jurisdiction":"site-a"}
        self.outcome = {"kind":"print_job","identity_template":template,"expected_ids":["SYN-A","SYN-B"]}
        a = "[Form.+] ID? SYN-A | site-a"
        b = "[Form.+] ID? SYN-B | site-a"
        self.assertEqual(self.verify(pdf([[a],[b]])),[])
        self.assertEqual(self.verify(pdf([["Instructions: "+b, a],[b]])),[])
        self.assertEqual(self.verify(pdf([[a],[a]])),["print_record_order"])
        self.assertEqual(self.verify(pdf([[b],[a]])),["print_record_order"])
        self.assertEqual(self.verify(pdf([[a],[b.replace("site-a","site-b")]])),["print_jurisdiction"])
        self.assertEqual(self.verify(pdf([[a],[b.replace("SYN-B","SYN-OTHER").replace("site-a","site-b")]])),
                         ["print_record_order","print_jurisdiction"])
        for first_page in ([a,a], ["Narrative: "+a], [a.replace("[Form.+]","[Form 2]")],
                           [a+" extra"], ["[Form.+]","ID? SYN-A | site-a"], [a,"[Form.+] ID?"],
                           ["XFormX ID? SYN-A | site-a"], [a.replace("|","/")]):
            with self.subTest(first_page=first_page), self.assertRaises(ValueError):
                self.verify(pdf([first_page,[b]]))

    def test_print_contract_selects_one_bounded_literal_identity(self):
        template = {"title":"【검수 결과표】","label":"기록번호","separator":"·","jurisdiction":"site-a"}
        rule = {"kind":"print_job","identity_template":template,"expected_ids":["SYN-A"]}
        printing.validate(rule)
        invalid = [dict(rule,identity_label="ID"), {"kind":"print_job","expected_ids":["SYN-A"]},
                   dict(rule,identity_template={**template,"selector":"any"}),
                   dict(rule,identity_template={**template,"title":"Header\nInjection"}),
                   dict(rule,identity_template={**template,"separator":" or "}),
                   dict(rule,identity_template={**template,"jurisdiction":"site-a|site-b"})]
        for candidate in invalid:
            with self.subTest(candidate=candidate),self.assertRaises(ValueError):
                printing.validate(candidate)

    @unittest.skipUnless(find_spec("playwright"), "requires Chromium")
    def test_real_korean_form_pdf_checks_every_page_title_id_jurisdiction_and_order(self):
        # page.pdf() authors a real, visible PDF for parser regression only.
        # The native job path separately rejects direct browser PDFs.
        from gargli.design_browser import browser_session
        template = {"title":"【검수 결과표】","label":"기록번호","separator":"·","jurisdiction":"site-a"}
        ids = [f"SYN-site-a-{number:03d}" for number in (2,3,4)]
        self.outcome = {"kind":"print_job","identity_template":template,"expected_ids":ids}
        with browser_session() as browser:
            page = browser.new_page()
            def render(title, rows):
                # Independently laid-out print columns introduce Poppler padding.
                pages = "".join(f'<article><header><b>{title}</b><span>기록번호</span>'
                                f'<span>{record} · {town}</span></header></article>' for record,town in rows)
                page.set_content('<meta charset="utf-8"><style>@page{size:A4;margin:20mm}'
                                 'header{display:grid;grid-template-columns:45mm 28mm auto;font:12pt sans-serif}'
                                 'header b{font-weight:400}article+article{break-before:page}</style>'+pages)
                return page.pdf(prefer_css_page_size=True,print_background=True)
            rows = [(record,"site-a") for record in ids]
            self.assertEqual(self.verify(render(template["title"],rows)),[])
            self.assertEqual(self.verify(render(template["title"],list(reversed(rows)))),["print_record_order"])
            self.assertEqual(self.verify(render(template["title"],[rows[0],(ids[1],"site-b"),rows[2]])),
                             ["print_jurisdiction"])
            with self.assertRaises(ValueError):
                self.verify(render("【배송 결과표】",rows))
            page.close()

    def test_frozen_pixels_use_original_bytes_and_independent_jobs(self):
        raw=pdf(["SYN-A","SYN-B"])
        ref=self.proof(raw,"reference")
        same=self.proof(raw,"target")
        budget=SimpleNamespace(remaining_pixels=16_000_000)
        self.assertEqual(printing.compare(ref,same,0,budget),[])
        self.assertLess(budget.remaining_pixels,16_000_000)
        self.assertEqual(printing.compare(ref,self.proof(pdf(["SYN-B","SYN-A"]),"target"),
                                         0,SimpleNamespace(remaining_pixels=16_000_000)),["print_pixels_or_geometry"])
        for key in ("job_id","native_receipt_sha256","preview_target_sha256"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                printing.compare(ref,{**same,key:ref[key]},0,budget)

    def test_cross_invocation_snapshot_parent_side_and_control_rejected(self):
        proof=self.proof(pdf(["SYN-A","SYN-B"]),"target")
        for key in ("nonce","case_id","parent_id","snapshot","baseline_sha256","contract"):
            with self.subTest(key=key),self.assertRaises(ValueError):
                printing.verify({**self.binding,key:"different"},"target","button",self.outcome,proof)
        for side,item in [("reference","button"),("target","other")]:
            with self.subTest(side=side,item=item),self.assertRaises(ValueError):
                printing.verify(self.binding,side,item,self.outcome,proof)
        with self.assertRaises(ValueError):
            printing.verify(self.binding,"target","button",self.outcome,{**proof,"pdf_sha256":"e"*64})

    def test_multiple_unowned_and_stale_saved_files_rejected(self):
        raw=pdf(["SYN-A"]); digest=sha256(raw).hexdigest()
        with TemporaryDirectory() as root:
            existing=Path(root)/"existing"
            existing.write_bytes(raw)
            for case in ("correct","wrong hash","extra","symlink","hardlink","stale"):
                with self.subTest(case=case),printing.virtual_output(root) as output:
                    dest=output.directory/"fixture.pdf"
                    if case=="symlink":
                        dest.symlink_to(existing)
                    elif case=="hardlink":
                        os.link(existing,dest)
                    else:
                        dest.write_bytes(raw)
                    if case=="extra":
                        (output.directory/".extra").touch()
                    if case=="stale":
                        os.utime(dest,(1,1))
                    if case=="correct":
                        self.assertEqual(printing._saved_bytes(output,dest.name,1_000_000_001,digest),raw)
                    else:
                        with self.assertRaises((ValueError,OSError)):
                            printing._saved_bytes(output,dest.name,1_000_000_001,
                                                  digest if case!="wrong hash" else "f"*64)

    @unittest.skipUnless(find_spec("playwright"), "requires Chromium")
    def test_real_keyboard_and_direct_page_pdf_do_not_replace_native_print(self):
        from gargli.design_browser import browser_session
        spec = {"kind": "activate", "selector": "#button", "key": "Enter", "outcome": self.outcome}
        case = {"id": "review", "state": "Ready", "control_contracts": [
            {"id": "button", "reference": spec, "target": spec}]}
        request = {"requirements": [{"id": "PRINT", "states": [{"case": "review", "kind": "screen"}]}],
                   "cases": [case], "contract": "a"*64, "snapshot": "b"*64,
                   "baseline_sha256": "c"*64, "nonce": "d"*64}
        with browser_session() as browser, TemporaryDirectory() as parent:
            page = browser.new_page()
            source = Path(parent)/"browser.html"
            source.write_text('<button id="button">Print</button><p>Record ID: SYN-A</p>')
            page.goto(source.as_uri())
            page.keyboard.press("Tab")
            observed = []
            with printing.virtual_output(parent) as output:
                @contextmanager
                def unbound_backend(_page, challenge):
                    def complete():
                        raw = page.pdf(format="A4")
                        (output.directory/challenge["filename"]).write_bytes(raw)
                        observed.append(bool(raw.startswith(b"%PDF-")))
                        return {key: challenge[key] for key in ("job_id", "filename", "binding_sha256",
                                                                 "document_url_sha256")} | {
                            "destination": "Save as PDF", "native_receipt_sha256": "e"*64,
                            "preview_target_sha256": "f"*64, "pdf_sha256": sha256(raw).hexdigest(),
                            "service_receipt_sha256": None}
                    yield printing.ArmedSave(output, "Save as PDF", complete)
                def trigger():
                    page.keyboard.press("Enter")
                    return [{"key": "Enter", "at_control": True}]
                with self.assertRaisesRegex(ValueError, "could not be verified"):
                    printing.capture(request, "PRINT", "review", "target", "button", page,
                                     self.outcome, trigger, unbound_backend)
            self.assertEqual(observed, [True])
            page.close()
