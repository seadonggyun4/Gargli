"""Native virtual-print evidence for one reviewed control and one required state.

The trusted platform adapter observes the browser's own virtual destination,
preview and save completion. Core owns the original keyboard input, challenge,
isolated output verification and PDF scoring. No print destination is supplied
by an MCP caller. The source application is never asked to generate a receipt.
"""
import base64
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import secrets
import stat
from tempfile import TemporaryDirectory
import time

from . import design_components, design_states, inputs

_LABEL_LIMIT = 64
_ID = re.compile(r"[\w][\w.-]{0,95}")
_NONCE = re.compile(r"[0-9a-f]{48}")


def tools_identity():
    """Fingerprint the native PDF inventory, text extractor and per-page rasterizer."""
    result = design_states.pdf_tools_identity()
    extractor = design_states._pdf_tool("pdftotext")
    if extractor is None:
        result["pdftotext"] = None
    else:
        with extractor.open("rb") as reader:
            from hashlib import file_digest
            result["pdftotext"] = file_digest(reader,"sha256").hexdigest()
    return result


def validate(outcome):
    inputs.fields(outcome, ("kind", "expected_ids"), ("identity_label", "identity_template"))
    if outcome["kind"] != "print_job" or ("identity_label" in outcome) == ("identity_template" in outcome):
        raise ValueError("Choose exactly one printed record label or complete identity template.")
    if "identity_template" in outcome:
        template = outcome["identity_template"]
        inputs.fields(template, ("title", "label", "separator", "jurisdiction"))
        for key, limit in (("title", 128), ("label", _LABEL_LIMIT), ("separator", 8)):
            literal = template[key]
            if (not isinstance(literal, str) or not 1 <= len(literal) <= limit or not literal.isprintable()
                    or literal != " ".join(literal.split())):
                raise ValueError("Expected a bounded literal using single spaces between printed words.")
        separator = template["separator"]
        if any(char.isalnum() or char.isspace() or char == "_" for char in separator):
            raise ValueError("The printed field separator must be visible punctuation or a symbol.")
        if not isinstance(template["jurisdiction"], str) or not _ID.fullmatch(template["jurisdiction"]):
            raise ValueError("Expected one exact synthetic jurisdiction identifier.")
    else:
        label = outcome["identity_label"]
        if (not isinstance(label, str) or not 1 <= len(label) <= _LABEL_LIMIT
                or label.strip() != label or not label.isprintable() or ":" in label or "：" in label):
            raise ValueError("Expected an exact, short printed record label.")
    ids = outcome["expected_ids"]
    if (not isinstance(ids, list) or not 1 <= len(ids) <= design_states.MAX_PAGES
            or not all(isinstance(value, str) and _ID.fullmatch(value) for value in ids)
            or len(ids) != len(set(ids))):
        raise ValueError("Expected one unique synthetic record identifier for each ordered A4 page.")


class _Output:
    def __init__(self, directory, descriptor):
        self.directory = directory
        self._fd = descriptor
        self._used = False

    def check_directory(self):
        if self._fd < 0:
            raise ValueError("The virtual output is closed.")
        named = self.directory.stat(follow_symlinks=False)
        if (not stat.S_ISDIR(named.st_mode) or named.st_uid != os.getuid()
                or stat.S_IMODE(named.st_mode) != 0o700 or not os.path.samestat(named, os.fstat(self._fd))):
            raise ValueError("The private virtual-print directory changed.")


@contextmanager
def virtual_output(parent):
    """Reserve a one-use empty folder before configuring the operator's PDF backend."""
    with TemporaryDirectory(prefix="gargli-print-job-", dir=Path(parent).resolve(strict=True)) as folder:
        directory = Path(folder)
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        output = _Output(directory, fd)
        try:
            output.check_directory()
            yield output
        finally:
            output._fd = -1
            os.close(fd)


@dataclass(frozen=True)
class ArmedSave:
    """Yield only after isolating physical printers and arming an independent observer.

    complete() returns the fields supplied to capture by the platform preview
    and save completion witness. Set destination from the observed virtual setting.
    """
    output: _Output
    destination: str
    complete: object


def _identity(row):
    return row.st_dev, row.st_ino, row.st_nlink, row.st_size, row.st_mode, row.st_mtime_ns, row.st_ctime_ns


def _saved_bytes(output, name, started, expected_digest):
    output.check_directory()
    if os.listdir(output._fd) != [name]:
        raise ValueError("Expected one new completed virtual-print artifact.")
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=output._fd)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        birth = getattr(before, "st_birthtime", None)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid() or before.st_nlink != 1
                or not 0 < before.st_size <= design_states.PDF_LIMIT or before.st_mtime_ns < started
                or (birth is not None and birth + math.ulp(birth) < started / 1e9)):
            raise ValueError("Invalid virtual-print output identity.")
        data = stream.read(design_states.PDF_LIMIT + 1)
        time.sleep(0.06)
        named = os.stat(name, dir_fd=output._fd, follow_symlinks=False)
        if (len(data) != before.st_size or _identity(before) != _identity(os.fstat(stream.fileno()))
                or _identity(before) != _identity(named) or os.listdir(output._fd) != [name]):
            raise ValueError("The observed output changed during collection.")
    output.check_directory()
    if (not data.startswith(b"%PDF-") or not data.rstrip().endswith(b"%%EOF")
            or sha256(data).hexdigest() != expected_digest):
        raise ValueError("The virtual file does not match the completed native print job.")
    return data


def _stamp(binding, side, control_id, outcome):
    if side not in ("reference", "target") or binding.get("kind") != "screen":
        raise ValueError("Expected the issued screen control on its selected side.")
    return inputs.digest([binding, side, control_id, outcome])


@contextmanager
def _events(page, selector, key):
    # Chromium's isolated execution world protects the listener from application
    # JS. Both trust and target are read at event time, before the page handler.
    session = page.context.new_cdp_session(page)
    try:
        # Page.printToPDF may itself emit beforeprint. A fresh native preview,
        # independently identified by the platform save witness, is required.
        previews = set()
        session.send("Target.setDiscoverTargets", {"discover": True, "filter": [{}]})
        prior = {target["targetId"] for target in
                 session.send("Target.getTargets", {"filter": [{}]})["targetInfos"]}
        def observe_preview(event):
            info = event["targetInfo"]
            if (info["targetId"] not in prior and info["type"] != "tab"
                    and info["url"].rstrip("/") == "chrome://print"):
                previews.add(sha256(info["targetId"].encode()).hexdigest())
        session.on("Target.targetCreated", observe_preview)
        session.on("Target.targetInfoChanged", observe_preview)
        fid = session.send("Page.getFrameTree")["frameTree"]["frame"]["id"]
        realm = session.send("Page.createIsolatedWorld", {"frameId": fid, "worldName":"Gargli print "+secrets.token_hex(8)})
        js = """([selector,key])=>{
          const node=document.activeElement;
          if (!node || !node.matches(selector)) throw Error('Unexpected focused control');
          const events=[];
          function add(s){if(events.length<4)events.push(s);}
          const action=key==='Click'?'click':'keydown';
          function down(e){const at=e.target===node || node.contains(e.target);
                           const exact=key==='Click'?e.button===0 && e.detail>0:!e.repeat && e.key===key;
                           add(e.isTrusted && at && exact ? 'action':'unreviewed');}
          function print(e){add(e.isTrusted && e.target===window ? 'beforeprint':'unreviewed');}
          document.addEventListener(action,down,true);window.addEventListener('beforeprint',print,true);
          return {events, close(){document.removeEventListener(action,down,true);
                                  window.removeEventListener('beforeprint',print,true);}};
        }"""
        info = session.send("Runtime.evaluate", {"contextId":realm["executionContextId"],
                            "expression":"("+js+")("+json.dumps([selector,key])+")"})
        if "exceptionDetails" in info or not info["result"].get("objectId"):
            raise ValueError("The reviewed native print control did not own the focus.")
        obj = info["result"]["objectId"]
        def read():
            events = session.send("Runtime.callFunctionOn",{"objectId":obj,
                    "functionDeclaration":"function(){return this.events.slice()}","returnByValue":True})["result"]["value"]
            return events, previews
        try:
            yield read
        finally:
            session.send("Runtime.callFunctionOn",{"objectId":obj,"functionDeclaration":"function(){this.close()}"})
    finally:
        session.detach()


def capture(request, parent, case_id, side, control_id, page, outcome, trigger, backend):
    """Arm the native witness, invoke the Core-owned keyboard callback once and collect its original file."""
    validate(outcome)
    if not callable(backend):
        raise ValueError("A trusted virtual-print backend must be selected before pressing the control.")
    binding = design_states._binding(request, parent, case_id)
    _, case = design_states._selection(request, parent, case_id)
    contract, = (c for c in case["control_contracts"] if c["id"] == control_id)
    spec = contract[side]
    if spec["outcome"] != outcome or spec["kind"] != "activate":
        raise ValueError("The native print action is outside the selected control contract.")
    key = {"Space":" ", "Enter":"Enter", "Click":"Click"}[spec["key"]]
    # Fragments are not sent in HTTP. Bind the actual navigation document used
    # by the parent capture; the deployed scorer also checks its receipt.
    from urllib.parse import urldefrag
    document = page.evaluate("() => performance.getEntriesByType('navigation')[0]?.name")
    if not isinstance(document, str) or not document or document == "about:blank":
        raise ValueError("The virtual print job requires its observed document.")
    doc_hash = sha256(urldefrag(document).url.encode()).hexdigest()
    nonce = secrets.token_hex(24)
    stamp = _stamp(binding,side,control_id,outcome)
    deployed = side == "target" and "service_routes" in request
    challenge = {"job_id":nonce,"filename":nonce+".pdf","binding_sha256":stamp,
                 "document_url_sha256":doc_hash,"deployed":deployed}
    phase = "platform setup"
    try:
        with backend(page, dict(challenge)) as sink:
            if (not isinstance(sink,ArmedSave) or sink.destination!="Save as PDF" or not callable(sink.complete)
                    or not isinstance(sink.output,_Output) or sink.output._used):
                raise ValueError("The independent virtual destination is unavailable.")
            sink.output.check_directory()
            if os.listdir(sink.output._fd):
                raise ValueError("Print job output directory must start empty.")
            sink.output._used=True
            started=time.time_ns()
            phase = "native input and preview"
            with _events(page,spec["selector"],key) as read:
                keys = trigger()
                phase = "virtual save completion"
                receipt = sink.complete()
                phase = "input and preview attribution"
                observed, previews = read()
                if (keys != [{"key":key,"at_control":True}] or observed != ["action","beforeprint"]
                        or previews != {receipt.get("preview_target_sha256")}):
                    raise ValueError("Missing trusted activation and native print event.")
            phase = "issued job receipt"
            inputs.fields(receipt, ("job_id","filename","binding_sha256","document_url_sha256","destination",
                              "preview_target_sha256","native_receipt_sha256","pdf_sha256","service_receipt_sha256"))
            if (any(receipt[k] != challenge[k] for k in ("job_id","filename","binding_sha256","document_url_sha256"))
                    or receipt["destination"] != "Save as PDF"
                    or not design_components.digest(receipt["native_receipt_sha256"])
                    or not design_components.digest(receipt["pdf_sha256"])
                    or (deployed and not design_components.digest(receipt["service_receipt_sha256"]))
                    or (not deployed and receipt["service_receipt_sha256"] is not None)):
                raise ValueError("The platform receipt did not attest this state and job.")
            phase = "original PDF file"
            raw = _saved_bytes(sink.output,challenge["filename"],started,receipt["pdf_sha256"])
            return {k:receipt[k] for k in ("job_id","binding_sha256","document_url_sha256","native_receipt_sha256",
                    "preview_target_sha256","pdf_sha256","service_receipt_sha256")} | {"pdf":base64.b64encode(raw).decode("ascii")}
    except Exception:
        raise ValueError(f"A completed native virtual print could not be verified for this control ({phase}).") from None


def _page_identity(path, page_number, outcome):
    raw = design_states._pdf_command(["pdftotext","-f",str(page_number),"-l",str(page_number),
                                     "-layout","-enc","UTF-8",str(path),"-"])
    if len(raw)>65536:
        raise ValueError("The printed page text exceeded its inspection budget.")
    lines = raw.decode("utf-8").splitlines()
    if "identity_template" in outcome:
        template = outcome["identity_template"]
        prefix = template["title"] + " " + template["label"]
        separator = " " + template["separator"] + " "
        found = []
        for line in lines:
            # Poppler -layout pads columns horizontally with spaces. Preserve
            # line boundaries, punctuation, Unicode and ID case exactly.
            line = re.sub(r"[ \t]+", " ", line.strip(" \t"))
            if line == prefix or line.startswith(prefix + " "):
                parts = line[len(prefix):].removeprefix(" ").split(separator)
                if len(parts) != 2 or not all(_ID.fullmatch(token) for token in parts):
                    raise ValueError("The printed identity row is incomplete or ambiguous.")
                found.append((parts[0], parts[1]))
        if len(found) != 1:
            raise ValueError("The page must contain one complete identity row for the reviewed form.")
        return found[0]
    marker = re.compile(r"^\s*"+re.escape(outcome["identity_label"])+r"\s*[:：]\s*(.*?)\s*$")
    ids = [m[1] for line in lines if (m:=marker.fullmatch(line))]
    if len(ids)!=1 or not _ID.fullmatch(ids[0]):
        raise ValueError("A printed page did not identify one synthetic record.")
    return ids[0], None


def verify(binding, side, control_id, outcome, proof):
    """Recompute count, A4 and ordered IDs from the actual private file bytes."""
    validate(outcome)
    inputs.fields(proof,("job_id","binding_sha256","document_url_sha256","native_receipt_sha256",
                         "preview_target_sha256","pdf_sha256","service_receipt_sha256","pdf"))
    if (not isinstance(proof["job_id"],str) or not _NONCE.fullmatch(proof["job_id"])
            or proof["binding_sha256"]!=_stamp(binding,side,control_id,outcome)
            or not all(design_components.digest(proof[k]) for k in
                       ("native_receipt_sha256","preview_target_sha256","document_url_sha256","pdf_sha256"))
            or (proof["service_receipt_sha256"] is not None and not design_components.digest(proof["service_receipt_sha256"]))):
        raise ValueError("Invalid or stale native print proof.")
    with TemporaryDirectory(prefix="gargli-native-print-score-") as folder:
        path=Path(folder)/"job.pdf"
        sizes, actual = design_states._pdf_sizes({"pdf":proof["pdf"]},path)
        if actual!=proof["pdf_sha256"]:
            raise ValueError("The PDF bytes disagree with the native save witness.")
        return page_identity_errors(path, sizes, outcome)


def page_identity_errors(path, sizes, outcome):
    """Check ordered recipient identities in each original page against the frozen contract."""
    validate(outcome)
    identities = [_page_identity(path,n,outcome) for n in range(1,len(sizes)+1)]
    ids = [record_id for record_id, _ in identities]
    errors=[]
    if any(abs(a-b)>1 for size in sizes for a,b in zip(sorted(size),(595.276,841.89))):
        errors.append("print_page_size")
    if len(ids)!=len(outcome["expected_ids"]):
        errors.append("print_page_count")
    if ids!=outcome["expected_ids"]:
        errors.append("print_record_order")
    if "identity_template" in outcome and any(
            jurisdiction != outcome["identity_template"]["jurisdiction"] for _, jurisdiction in identities):
        errors.append("print_jurisdiction")
    return errors


def compare(reference_proof,target_proof,tolerance,batch):
    """Compare all pages at the frozen visual threshold and charge the normal render budget."""
    if (reference_proof["job_id"]==target_proof["job_id"]
            or reference_proof["preview_target_sha256"]==target_proof["preview_target_sha256"]
            or reference_proof["native_receipt_sha256"]==target_proof["native_receipt_sha256"]):
        raise ValueError("This print transaction was reused on two sides.")
    measured=design_states._print_result({"pdf":reference_proof["pdf"]},{"pdf":target_proof["pdf"]},
                                        {"max_changed_fraction":tolerance},batch)
    return [] if measured["status"]=="PASS" else ["print_pixels_or_geometry"]
