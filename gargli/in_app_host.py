"""Verify authority-signed, original Codex in-app observations before native scoring.

The browser host owns the signing key. The verifier only consumes an explicitly
pinned public key and evidence for an already reserved grouped-state request.
"""

import base64
import binascii
import hashlib
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path

from . import design_browser, design_states, inputs

NAMESPACE = "gargli-in-app-host-v1"
_SIGNER = "gargli-host"
_SSH_KEYGEN = "/usr/bin/ssh-keygen"
_KEY_PREFIX = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"
_PNG_START = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
_ORIGINAL_PDF = b"%PDF-"
_DIGEST = re.compile(r"[a-f0-9]{64}")
_OPAQUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_MAX_OBSERVATION_MS = 300_000


def canonical_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def validate_authority(authority):
    inputs.fields(authority, ("public_key",))
    key = authority["public_key"]
    if not isinstance(key, str) or not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", key):
        raise ValueError("Expected a single pinned Ed25519 public key.")
    wire = base64.b64decode(key.removeprefix("ssh-ed25519 "), validate=True)
    if len(wire) != len(_KEY_PREFIX) + 32 or not wire.startswith(_KEY_PREFIX):
        raise ValueError("Invalid SSH Ed25519 key encoding.")
    return {"public_key": key}


def _verify_signature(key, statement, signature):
    message = canonical_bytes(statement)
    if (len(message) > 128 * 1024 or not isinstance(signature, str) or not signature.isascii()
            or len(signature) > 4096 or not signature.startswith("-----BEGIN SSH SIGNATURE-----\n")
            or not signature.rstrip("\n").endswith("\n-----END SSH SIGNATURE-----")):
        raise ValueError("Invalid signed host statement.")
    try:
        with tempfile.TemporaryDirectory(prefix="gargli-host-signature-") as folder:
            allowed, signed = Path(folder, "allowed"), Path(folder, "signature")
            allowed.write_text(f"{_SIGNER} {key}\n", encoding="ascii")
            signed.write_text(signature, encoding="ascii")
            checked = subprocess.run(
                [_SSH_KEYGEN, "-Y", "verify", "-f", str(allowed), "-I", _SIGNER,
                 "-n", NAMESPACE, "-s", str(signed)], input=message,
                cwd=folder, env={"LC_ALL":"C"}, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError("Host signature verification is unavailable.") from error
    if checked.returncode != 0:
        raise ValueError("The pinned authority did not sign this host observation.")


def _digest(value):
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ValueError("Invalid host artifact digest.")
    return value


def _id(value):
    if not isinstance(value, str) or not _OPAQUE.fullmatch(value):
        raise ValueError("Invalid host observation identifier.")
    return value


def challenge(request, parent, child, side, envelope, *, repeat=False):
    """Project the Core-issued challenge and the exact native evidence to sign."""
    fields = ("binding", "side", "input_sha256", "payload")
    deployed = "service_routes" in request and side == "target"
    inputs.fields(envelope, (*fields, "deployment") if deployed else fields, ("host_evidence",))
    issued = request["host_challenge"]
    inputs.fields(issued, ("request_id", "run_id", "issued_at_ms"))
    for field in ("request_id", "run_id"):
        inputs.word(issued[field])
    if type(issued["issued_at_ms"]) is not int or issued["issued_at_ms"] <= 0:
        raise ValueError("Host evidence requires an issued official request and run.")
    binding = design_states._binding(request, parent, child)
    _, case = design_states._selection(request, parent, child)
    source = request["snapshot"] if deployed else request["entries"][case[side]]
    if (side not in ("reference", "target") or side != envelope["side"]
            or canonical_bytes(binding) != canonical_bytes(envelope["binding"])
            or _digest(source) != envelope["input_sha256"]):
        raise ValueError("Host observation is outside the registered state or source.")
    for field in ("nonce", "contract", "baseline_sha256", "snapshot", "case_sha256"):
        _digest(binding[field])
    native = {key: value for key, value in envelope.items() if key != "host_evidence"}
    return {**issued, **binding, "side": side, "sample": "repeat" if repeat else "primary", "input_sha256": source,
            "envelope_sha256": inputs.digest(native)}


def _file_hash(data, prefix, limit):
    if not isinstance(data, str) or not 0 < len(data) <= 4 * ((limit + 2) // 3):
        raise ValueError("Missing or oversized original host artifact.")
    try:
        blob = base64.b64decode(data, validate=True)
    except binascii.Error as error:
        raise ValueError("Invalid host artifact encoding.") from error
    if len(blob) > limit or not blob.startswith(prefix):
        raise ValueError("The original host artifact has an unexpected format.")
    return hashlib.sha256(blob).hexdigest()


def _observed_at(value, issued, now):
    if type(value) is not int or not issued <= value <= min(now, issued + _MAX_OBSERVATION_MS):
        raise ValueError("Host event falls outside the issued observation window.")
    return value


def _unique(seen, category, value):
    entry = category + ":" + _id(value)
    if entry in seen:
        raise ValueError("Host event or print job was reused.")
    seen.add(entry)


def _frames(claim, payload, kind, issued, now, seen):
    frames = claim["frames"]
    names = {"screen": ("frame",), "keyboard": ("frame", "final_frame"), "a4": ()}[kind]
    inputs.fields(frames, names)
    times = []
    for name in names:
        original = payload[name]
        frame = frames[name]
        fields = ("event_id", "at_ms", "source", "sha256", "box", "position_space")
        if "surface_evidence" in original:
            inputs.fields(frame, (*fields, "crop"))
            if canonical_bytes(frame["crop"]) != canonical_bytes(original["surface_evidence"]["clip"]):
                raise ValueError("The host captured different absolute bounds of the retained region.")
        else:
            inputs.fields(frame, fields)
        if (frame["source"] != "original-lossless-png" or canonical_bytes(frame["box"]) != canonical_bytes(original["box"])
                or frame["position_space"] != original["position_space"]
                or _file_hash(original["png"], _PNG_START, design_browser.MAX_ASSET) != frame["sha256"]):
            raise ValueError("Signed capture is not the native frame or its registered bounds.")
        _unique(seen, "event", frame["event_id"])
        times.append(_observed_at(frame["at_ms"], issued, now))
    if times != sorted(times):
        raise ValueError("The host capture sequence is out of order.")


def _jobs(claim, case, payload, side, kind, issued, now, seen):
    jobs = claim["print_jobs"]
    specs = {c["id"]:c[side] for c in case.get("control_contracts", ())
             if (c[side].get("outcome") or {}).get("kind") == "print_job"}
    inputs.fields(jobs, ("$a4",) if kind == "a4" else tuple(specs))
    for name, job in jobs.items():
        inputs.fields(job, ("key_event_id", "key_at_ms", "key", "tab_id", "document_id",
                            "document_url_sha256", "job_id", "trigger_event_id", "job_at_ms",
                            "completed_at_ms", "status", "source", "sha256", "preview_target_sha256",
                            "native_receipt_sha256"))
        if (job["source"] != "original-print-job-pdf" or job["status"] != "completed"
                or job["trigger_event_id"] != job["key_event_id"]
                or any(job[k] != claim[k] for k in ("tab_id","document_id","document_url_sha256"))
                or not isinstance(job["job_id"], str) or not re.fullmatch(r"[0-9a-f]{48}", job["job_id"])):
            raise ValueError("Missing same-document key and completed original print job.")
        times = [_observed_at(job[k], issued, now) for k in ("key_at_ms","job_at_ms","completed_at_ms")]
        if times != sorted(times) or (kind != "a4" and times[0] < claim["frames"]["frame"]["at_ms"]):
            raise ValueError("Print artifact predates its triggering action.")
        if kind == "a4":
            if job["key"] not in ("Enter", "Space", "PrintShortcut"):
                raise ValueError("Expected a physical print activation.")
            artifact = payload["pdf"]
        else:
            spec = specs[name]
            sample, = (row for row in payload["reviewed_controls"] if row["id"] == name)
            activation = sample["activation"]
            inputs.fields(activation, ("kind", "input", "proof"))
            key = spec["key"]
            proof = activation["proof"]
            if (key not in ("Enter", "Space", "Click") or job["key"] != key
                    or activation["kind"] != "print_job"
                    or activation["input"] != [{"key": " " if key == "Space" else key, "at_control": True}]
                    or any(job[k] != proof[k] for k in ("job_id", "document_url_sha256",
                            "native_receipt_sha256", "preview_target_sha256"))
                    or job["sha256"] != proof["pdf_sha256"]):
                raise ValueError("Print action and original PDF belong to different observations.")
            artifact = proof["pdf"]
        if _file_hash(artifact, _ORIGINAL_PDF, design_states.PDF_LIMIT) != job["sha256"]:
            raise ValueError("Original print file differs from issued job output.")
        _unique(seen, "event", job["key_event_id"])
        _unique(seen, "job", job["job_id"])
        for key in ("preview_target_sha256", "native_receipt_sha256"):
            _unique(seen, key, _digest(job[key]))


def verify(request, parent, child, side, envelope, authority, replayed, *, repeat=False):
    """Authenticate one native side and return its one-use IDs, without issuing a verdict."""
    try:
        authority = validate_authority(authority)
        evidence = envelope["host_evidence"]
        inputs.fields(evidence, ("statement", "signature"))
        claim = evidence["statement"]
        inputs.fields(claim, ("version", "challenge", "tab_id", "document_id",
                              "document_url_sha256", "viewport", "dpr", "scale", "frames", "print_jobs"))
        _verify_signature(authority["public_key"], claim, evidence["signature"])
        expected = challenge(request, parent, child, side, envelope, repeat=repeat)
        state, case = design_states._selection(request, parent, child)
        if (type(claim["version"]) is not int or claim["version"] != 1
                or canonical_bytes(claim["challenge"]) != canonical_bytes(expected)
                or canonical_bytes(claim["viewport"]) != canonical_bytes(case["viewport"])
                or any(type(claim[k]) not in (int, float) or claim[k] != 1 for k in ("dpr","scale"))):
            raise ValueError("Signed host evidence differs from the issued capture context.")
        _id(claim["tab_id"])
        _id(claim["document_id"])
        _digest(claim["document_url_sha256"])
        if "deployment" in envelope and claim["document_url_sha256"] != envelope["deployment"]["document_url_sha256"]:
            raise ValueError("Signed host document differs from the served response.")
        seen = set()
        issued = expected["issued_at_ms"]
        now = time.time_ns() // 1_000_000
        _frames(claim, envelope["payload"], state["kind"], issued, now, seen)
        _jobs(claim, case, envelope["payload"], side, state["kind"], issued, now, seen)
        if seen.intersection(replayed):
            raise ValueError("Host event or print job was already consumed.")
        return seen
    except (KeyError, TypeError, OverflowError, IndexError, RecursionError) as error:
        raise ValueError("Malformed or incomplete original host evidence.") from error
