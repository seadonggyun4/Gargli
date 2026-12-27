import base64
import copy
import hashlib
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from gargli import design_states, in_app_host, png
from test_control_print import pdf


def sha(value):
    return hashlib.sha256(value).hexdigest()


def encoded(value):
    return base64.b64encode(value).decode("ascii")


@unittest.skipUnless(Path("/usr/bin/ssh-keygen").is_file(), "requires OpenSSH SSHSIG verification")
class HostProof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix="gargli-test-host-key-")
        cls.addClassCleanup(temp.cleanup)
        cls.key = Path(temp.name, "fixture")
        cls.other = Path(temp.name, "other")
        for path in (cls.key,cls.other):
            subprocess.run(["/usr/bin/ssh-keygen","-q","-t","ed25519","-N","","-f",str(path)],
                           check=True, stdin=subprocess.DEVNULL)
        cls.authority = {"public_key": " ".join(cls.key.with_suffix(".pub").read_text().split()[:2])}
        cls.image = png._encoded([bytes([30, 40, 50])], 1, 1, 2)
        cls.pdf = pdf(["SYN-A"])

    def setUp(self):
        self.side = "target"
        self.request = {"requirements":[{"id":"screen","states":[{"case":"one","kind":"screen"}]}],
                        "entries":{"ref.html":"5"*64,"target.html":"6"*64},
                        "nonce":"1"*64,"contract":"2"*64,"baseline_sha256":"3"*64,"snapshot":"4"*64,
                        "cases":[{"id":"one","state":"open","viewport":{"width":800,"height":600},
                                  "reference":"ref.html","target":"target.html"}],
                        "host_challenge":{"request_id":"req-1","run_id":"run-1",
                                          "issued_at_ms":time.time_ns()//1_000_000-50}}
        self.ms = self.request["host_challenge"]["issued_at_ms"]+1
        self.url = sha(b"document")
        self.box = {"x":0,"y":0,"width":1,"height":1}
        self.envelope = self.envelope_for({"frame":{"png":encoded(self.image), "box":self.box,
                                                  "position_space":"document"}})
        self.statement = {"version":1,"tab_id":"tab-a","document_id":"document-a","document_url_sha256":self.url,
                          "viewport":{"width":800,"height":600},"dpr":1,"scale":1,
                          "frames":{"frame":{"event_id":"capture-1","at_ms":self.ms,
                                            "source":"original-lossless-png","sha256":sha(self.image),
                                            "box":self.box,"position_space":"document"}},"print_jobs":{}}

    def envelope_for(self, payload):
        return design_states._envelope(self.request, "screen", "one", self.side, "6"*64, payload)

    def seal(self, *, key=None, repeat=False):
        self.statement["challenge"] = in_app_host.challenge(self.request,"screen","one",self.side,self.envelope,repeat=repeat)
        signature = subprocess.run(["/usr/bin/ssh-keygen","-Y","sign","-n",in_app_host.NAMESPACE,
                                    "-f",str(key or self.key)], input=in_app_host.canonical_bytes(self.statement),
                                   capture_output=True, check=True).stdout.decode("ascii")
        self.envelope["host_evidence"] = {"statement":copy.deepcopy(self.statement),"signature":signature}

    def verify(self, seen=(), *, repeat=False):
        return in_app_host.verify(self.request,"screen","one",self.side,self.envelope,self.authority,seen,repeat=repeat)

    def configure_print(self, standalone):
        job = {"key_event_id":"press-1","key_at_ms":self.ms,"key":"Enter","tab_id":"tab-a",
               "document_id":"document-a","document_url_sha256":self.url,"job_id":"e"*48,
               "trigger_event_id":"press-1","job_at_ms":self.ms+1,"completed_at_ms":self.ms+2,
               "status":"completed","source":"original-print-job-pdf","sha256":sha(self.pdf),
               "preview_target_sha256":sha(b"preview"),"native_receipt_sha256":sha(b"os-receipt")}
        name = "$a4" if standalone else "print-current"
        self.statement["print_jobs"] = {name:job}
        if standalone:
            self.request["requirements"][0]["states"][0]["kind"] = "a4"
            self.envelope = self.envelope_for({"pdf":encoded(self.pdf)})
            self.statement["frames"] = {}
        else:
            spec = {"kind":"activate","key":"Enter","outcome":{"kind":"print_job"}}
            self.request["cases"][0]["control_contracts"] = [{"id":name,"reference":spec,"target":spec}]
            proof = {k:job[k] for k in ("job_id","document_url_sha256","native_receipt_sha256","preview_target_sha256")}
            proof.update(pdf_sha256=sha(self.pdf),pdf=encoded(self.pdf))
            sample = {"id":name,"activation":{"kind":"print_job","input":[{"key":"Enter","at_control":True}],"proof":proof}}
            self.envelope = self.envelope_for({**self.envelope["payload"],"reviewed_controls":[sample]})
        return job

    def test_repeated_samples_have_their_own_signed_scope(self):
        self.seal()
        with self.assertRaises(ValueError):
            self.verify(repeat=True)
        self.seal(repeat=True)
        self.assertEqual(self.verify(repeat=True), {"event:capture-1"})
        with self.assertRaises(ValueError):
            self.verify()

    def test_signed_original_and_single_use(self):
        self.seal()
        events = self.verify()
        self.assertEqual(events, {"event:capture-1"})
        with self.assertRaises(ValueError):
            self.verify(events)

    def test_unsigned_unpinned_or_tampered_statement(self):
        with self.assertRaises(ValueError):
            self.verify()
        self.seal(key=self.other)
        with self.assertRaises(ValueError):
            self.verify()
        self.seal()
        self.envelope["host_evidence"]["statement"]["tab_id"] = "tab-forged"
        with self.assertRaises(ValueError):
            self.verify()

    def test_entire_native_envelope_and_issued_context_are_bound(self):
        self.seal()
        self.envelope["payload"]["frame"]["controls"] = []
        with self.assertRaises(ValueError):
            self.verify()
        del self.envelope["payload"]["frame"]["controls"]
        for name in ("run_id","request_id"):
            with self.subTest(name=name):
                old = self.request["host_challenge"][name]
                self.request["host_challenge"][name] = "other"
                with self.assertRaises(ValueError):
                    self.verify()
                self.request["host_challenge"][name] = old
        for name in ("snapshot","nonce","contract","baseline_sha256"):
            old = self.request[name]
            self.request[name] = "b"*64
            with self.assertRaises(ValueError):
                self.verify()
            self.request[name] = old
        self.envelope["input_sha256"] = "b"*64
        with self.assertRaises(ValueError):
            self.verify()

    def test_deployment_document_matches_host_and_receipt_vector_is_signed(self):
        self.request["service_routes"] = {"routes":["main"]}
        self.envelope.update(input_sha256=self.request["snapshot"],
                             deployment={"document_url_sha256":self.url, "responses":["A"]})
        self.seal()
        self.verify()
        self.envelope["deployment"]["responses"] = ["B"]
        with self.assertRaises(ValueError):
            self.verify()
        self.envelope["deployment"]["document_url_sha256"] = "b"*64
        self.seal()
        with self.assertRaises(ValueError):
            self.verify()

    def test_original_format_dimensions_bounds_and_time(self):
        frame = self.statement["frames"]["frame"]
        for owner, member, bad in ((frame,"source","transcoded-png"),(frame,"sha256","a"*64),
                                    (frame,"box",{**self.box,"width":2}),(frame,"at_ms",self.ms-5),
                                    (frame,"at_ms",self.ms+1_000_000),(self.statement,"dpr",True),
                                    (self.statement,"scale",2),(self.statement,"viewport",{"width":20,"height":10})):
            with self.subTest(member=member,bad=bad):
                good = owner[member]
                owner[member] = bad
                self.seal()
                with self.assertRaises(ValueError):
                    self.verify()
                owner[member] = good
        jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF"
        frame["sha256"] = sha(jpeg)
        self.envelope["payload"]["frame"]["png"] = encoded(jpeg)
        self.seal()
        with self.assertRaises(ValueError):
            self.verify()

    def test_content_surface_absolute_clip_is_attested(self):
        self.envelope["payload"]["frame"]["surface_evidence"] = {"clip": {**self.box, "x":220}}
        self.seal()
        with self.assertRaises(ValueError):
            self.verify()
        self.statement["frames"]["frame"]["crop"] = {**self.box, "x":10}
        self.seal()
        with self.assertRaises(ValueError):
            self.verify()
        self.statement["frames"]["frame"]["crop"]["x"] = 220
        self.seal()
        self.verify()

    def test_keyboard_state_requires_independent_after_capture(self):
        self.request["requirements"][0]["states"][0]["kind"] = "keyboard"
        frame = self.envelope["payload"]["frame"]
        self.envelope = self.envelope_for({"frame":frame,"final_frame":frame,"trace":[]})
        self.seal()
        with self.assertRaises(ValueError):
            self.verify()
        self.statement["frames"]["final_frame"] = dict(self.statement["frames"]["frame"])
        self.seal()
        with self.assertRaises(ValueError):
            self.verify()
        self.statement["frames"]["final_frame"].update(at_ms=self.ms+3,event_id="capture-2")
        self.seal()
        self.assertEqual(len(self.verify()), 2)

    def test_issued_print_is_linked_to_key_and_corresponding_pdf(self):
        job = self.configure_print(False)
        self.seal()
        events = self.verify()
        self.assertTrue({"event:press-1","job:"+"e"*48} <= events)
        for member,bad in (("status","cancelled"),("key","Space"),("tab_id","tab-b"),("document_id","doc-b"),
                           ("document_url_sha256",sha(b"different")),("source","regenerated-pdf"),
                           ("trigger_event_id","press-2"),("sha256",sha(b"wrong-file")),
                           ("job_at_ms",self.ms-1),("job_id","a"*48)):
            with self.subTest(member=member):
                good = job[member]
                job[member] = bad
                self.seal()
                with self.assertRaises(ValueError):
                    self.verify()
                job[member] = good
        self.envelope["payload"]["reviewed_controls"][0]["activation"]["proof"]["pdf"] = encoded(pdf(["SYN-B"]))
        self.seal()
        with self.assertRaises(ValueError):
            self.verify()

    def test_standalone_a4_requires_original_completed_job_and_unique_preview(self):
        job = self.configure_print(True)
        self.seal()
        ids = self.verify()
        for value in ids:
            with self.assertRaises(ValueError):
                self.verify({value})
        job["source"] = "page.pdf"
        self.seal()
        with self.assertRaises(ValueError):
            self.verify()

    def test_only_single_canonical_authority_is_supported(self):
        for key in (self.authority["public_key"]+" comment", self.authority["public_key"]+"\n",
                    "ssh-ed25519 "+"A"*68, "file:///path", "ssh-rsa SOMEKEY"):
            with self.subTest(key=key[:14]), self.assertRaises(ValueError):
                in_app_host.validate_authority({"public_key":key})
