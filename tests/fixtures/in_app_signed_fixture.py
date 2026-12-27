"""Fixture original PNG/PDF generator and private issuer; never install as a host."""
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

source = Path(sys.argv[1])
sys.path[:0] = [str(source), str(source / "tests")]
from gargli import inputs
import test_control_print
from test_control_print_policy import GroupedPrintPolicy

host = Path(__file__).resolve().parent
scope = json.loads((host / "frozen-scope.json").read_text())
scenario = (host / "scenario").read_text()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def signed_side(public, side, capture=1):
    binding = public["binding"]
    child = binding["case_id"]
    print_state = child == "closed-case"
    target_print = print_state and side == "target"
    mode = scenario if target_print else "valid"
    selected = next(c for c in scope["cases"] if c["id"] == child)
    sample_control, = scope["cases"][0]["control_contracts"]
    assert selected["viewport"] == public["viewport"]
    for expected_side in ("reference", "target"):
        assert scope["entries"][selected[expected_side]] == public["inputs"][expected_side]
    request = {**binding, **scope}
    changed = (11 if mode == "screen-pixel" else 10) if target_print else 0
    pdf = GroupedPrintPolicy.document(mark=mode == "pdf-pixel")
    records = sample_control[side]["outcome"]["expected_ids"]
    if mode == "wrong-recipient":
        pdf = GroupedPrintPolicy.document(record="SYN-OTHER")
    elif len(records) > 1:
        pdf = test_control_print.pdf(list(reversed(records)) if mode == "wrong-order" else records)
    envelope = GroupedPrintPolicy.envelope(request, selected, side, sample_control, changed, pdf)
    assert envelope["binding"] == binding
    payload = envelope["payload"]
    frame = payload["frame"]
    if not print_state:
        del payload["reviewed_controls"]
        frame.update(controls=[], boxes=[])
    if mode == "unsigned":
        return envelope

    now = time.time_ns() // 1_000_000
    run_id = binding["host_challenge"]["run_id"]
    capture_id = f"{run_id}-{child}-{side}-capture-{capture}"
    if scenario in ("replay", "batch-replay") and side == "target":
        capture_id = f"{run_id}-reused-capture"
    doc_url = digest((side + "url").encode())
    if print_state:
        sample, = payload["reviewed_controls"]
        proof = sample["activation"]["proof"]
        tag = f"{run_id}-{child}-{side}-{capture}"
        for name in ("job_id", "native_receipt_sha256", "preview_target_sha256"):
            value = digest(f"{tag}-{name}".encode())
            proof[name] = value[:48] if name == "job_id" else value
    statement = {"version": 1, "challenge": {**binding["host_challenge"], **binding, "side": side,
                                              "sample": "primary" if capture == 1 else "repeat",
                                              "input_sha256": envelope["input_sha256"],
                                              "envelope_sha256": inputs.digest(envelope)},
                 "tab_id": "test-tab-" + side, "document_id": "test-document-" + side,
                 "document_url_sha256": doc_url, "viewport": public["viewport"], "dpr": 1, "scale": 1,
                 "frames": {"frame": {"event_id": capture_id, "at_ms": now, "source": "original-lossless-png",
                                      "sha256": digest(base64.b64decode(frame["png"])), "box": frame["box"],
                                      "position_space": frame["position_space"]}}, "print_jobs": {}}

    if print_state:
        key_event = f"{run_id}-{child}-{side}-key-{capture}"
        statement["print_jobs"][sample["id"]] = {
            "key_event_id": key_event, "key_at_ms": now, "key": "Enter",
            "tab_id": statement["tab_id"], "document_id": statement["document_id"],
            "document_url_sha256": doc_url, "job_id": proof["job_id"], "trigger_event_id": key_event,
            "job_at_ms": now, "completed_at_ms": now, "status": "canceled" if mode == "canceled" else "completed",
            "source": "original-print-job-pdf", "sha256": digest(pdf),
            "preview_target_sha256": proof["preview_target_sha256"],
            "native_receipt_sha256": proof["native_receipt_sha256"]}
        if mode == "wrong-tab":
            statement["print_jobs"][sample["id"]]["tab_id"] = "unrelated-tab"
    if mode == "wrong-snapshot":
        statement["challenge"]["snapshot"] = "0" * 64
    message = json.dumps(statement, ensure_ascii=False, allow_nan=False,
                         sort_keys=True, separators=(",", ":")).encode("utf-8")
    signature = subprocess.run(["/usr/bin/ssh-keygen", "-Y", "sign", "-n",
                                "gargli-in-app-host-v1", "-f", str(host / "test-only-key")],
                               input=message, capture_output=True, check=True, timeout=5).stdout.decode("ascii")
    envelope["host_evidence"] = {"statement": statement, "signature": signature}
    if mode == "tampered":
        frame["png"] = GroupedPrintPolicy.envelope(request, selected, side, sample_control, 0,
                                                    pdf)["payload"]["frame"]["png"]
    return envelope


public = json.load(sys.stdin)
assert set(public) == {"version", "binding", "viewport", "inputs"}
with (host / "calls").open("a") as calls:
    calls.write(json.dumps(public["binding"]) + "\n")
packet = {"reference": signed_side(public, "reference"), "current": signed_side(public, "target")}
if scenario == "screen-pixel" and public["binding"]["case_id"] == "closed-case":
    packet["repeat_reference"] = signed_side(public, "reference", 2)
    packet["repeat_current"] = signed_side(public, "target", 2)
print(json.dumps(packet))
