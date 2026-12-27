"""Invocation-bound cases-json receipts for a reviewed multi-service business check."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from hashlib import sha256
import json
import re
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory

from . import design_components, design_state_service, design_states, inputs
from .browser import _open_input


_PACKET_LIMIT = 128 * 1024  # 64 bounded, digest-only transaction rows
_VERDICTS = {"PASS":"CASE_PASSED", "FAIL":"CASE_FAILED", "SKIP":"CASE_SKIPPED",
             "UNVERIFIED":"CASE_UNVERIFIED", "NEEDS_JUDGMENT":"NEEDS_JUDGMENT"}
_BAD = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError)


def _context(request, case):
    return {"kind":"business-cases-v2" if request["schema"]=="gargli-business-v2" else design_components.BUSINESS,
            "case_id":case, "snapshot":request["snapshot"],
            "contract":request["contract"], "run_id":request["run_id"],
            "challenge":request["cases"][case], "definition_sha256":request["definition_sha256"]}


def _filename(case):
    return inputs.digest([design_components.BUSINESS,case]) + ".json"


def record(request, case_id, *, status, observed, responses, document_url_sha256):
    """Seal a trusted checker's observed result and actual HTTP transactions for this case.

    The operator must authenticate each transaction and its fresh case challenge.
    A hash of a static asset alone cannot authenticate any individual delivery.
    Raw text, URLs and response bytes are not included in the returned receipt.
    """
    if (request.get("schema") != "gargli-business-v1" or status not in _VERDICTS
            or not isinstance(observed,str) or not observed.strip() or len(observed) > 2048
            or not isinstance(responses,list) or not 1 <= len(responses) <= 64
            or not design_components.digest(document_url_sha256)):
        raise ValueError("Expected a measured case verdict and bounded business observations.")
    context = _context(request,case_id)
    if any(not isinstance(row,dict) or row.get("challenge") != context["challenge"] for row in responses):
        raise ValueError("Business transactions must authenticate the active case challenge.")
    packet = {"binding":context, "status":status, "observation_sha256":inputs.digest(observed),
              "document_url_sha256":document_url_sha256, "responses":responses}
    data = json.dumps(packet,sort_keys=True,ensure_ascii=True,separators=(",",":")).encode()
    if len(data) > _PACKET_LIMIT:
        raise ValueError("Oversize business case evidence.")
    with (Path(request["evidence_root"])/_filename(case_id)).open("xb") as out:
        out.write(data)
    return {"id":case_id, "status":"OBSERVED", "packet_sha256":sha256(data).hexdigest()}


def unverified(code):
    return {"code":code, "status":"UNVERIFIED", "evidence":"",
            "observed":"No verified observation for this business case."}


@contextmanager
def invocation(binding, snapshot, contract, run, cases):
    with TemporaryDirectory(prefix="gargli-business-") as temp:
        yield Batch(Path(temp),binding,snapshot,contract,run,cases)


class Batch:
    def __init__(self, folder, binding, snapshot, contract, run, cases):
        self.binding = binding
        self.definition = binding["component_set"]
        self.bound = (design_components.digest(snapshot) and self.definition["target_snapshot"] == snapshot
                      and design_components.digest(contract) and isinstance(run,str)
                      and re.fullmatch(r"[0-9a-f]{32}",run) is not None
                      and set(cases) <= self.definition["required_routes"].keys())
        self.requested = cases
        self.path = folder/"request.json"
        self.packets = folder/"packets"
        self.packets.mkdir(mode=0o700)
        self.request = {"schema":"gargli-business-v1", "snapshot":snapshot, "contract":contract, "run_id":run,
                        "definition_sha256":inputs.digest(self.definition), "evidence_root":str(self.packets),
                        "cases":{}, "routes":{}, "required_routes":{}, "required_requests":{}}

        if self.definition.get("purpose") == "business-cases-v2":
            self.request.update(schema="gargli-business-v2", workflows={})

    def select(self, before):
        """A case may run only after every member required by that case is verified."""
        routes = self.definition["routes"]
        required = self.definition["required_routes"]
        for case in self.requested:
            keys = required[case]
            members = {routes[key]["member"] for key in keys}
            if all(before.get("members",{}).get(name,{}).get("reason") == "VERIFIED" for name in members):
                self.request["cases"][case] = secrets.token_hex(32)
                if "workflows" in self.request:
                    from . import business_workflow
                    self.request["workflows"][case] = business_workflow.prepare(self.definition["workflows"][case])
                self.request["required_routes"][case] = keys
                self.request["required_requests"][case] = self.definition["required_requests"][case]
                self.request["routes"].update({key:routes[key] for key in keys})
        self.path.write_text(json.dumps(self.request,separators=(",",":")),encoding="utf-8")
        return list(self.request["cases"])

    def _score_one(self, case, receipt, audit):
        inputs.fields(receipt,("id","status","packet_sha256"))
        if receipt["status"] != "OBSERVED" or not design_components.digest(receipt["packet_sha256"]):
            return unverified("BUSINESS_EVIDENCE_UNVERIFIED"), ()
        limit = _PACKET_LIMIT
        if "workflows" in self.request:
            from . import business_workflow
            limit = business_workflow.PACKET_LIMIT
        with _open_input(self.packets,_filename(case)) as handle:
            content = handle.read(limit+1)
        if len(content)>limit or sha256(content).hexdigest()!=receipt["packet_sha256"]:
            return unverified("BUSINESS_PACKET_MISMATCH"), ()
        packet = json.loads(content,object_pairs_hook=inputs._unique,parse_constant=inputs.invalid_constant)
        if "workflows" in self.request:
            from . import business_workflow
            return business_workflow.score(self, case, packet, receipt["packet_sha256"], audit)
        inputs.fields(packet,("binding","status","observation_sha256","document_url_sha256","responses"))
        context = _context(self.request,case)
        if packet["binding"] != context:
            return unverified("BUSINESS_CASE_BINDING_MISMATCH"), ()
        status = packet["status"]
        observed = packet["observation_sha256"]
        rows = packet["responses"]
        if (status not in _VERDICTS or not design_components.digest(observed)
                or not isinstance(rows,list) or not 1<=len(rows)<=64):
            return unverified("BUSINESS_EVIDENCE_UNVERIFIED"), ()
        if any(not isinstance(row,dict) or row.get("challenge")!=context["challenge"] for row in rows):
            return unverified("BUSINESS_RESPONSE_REPLAY"), ()
        expected = Counter((key,hash_) for key,hashes in self.definition["required_requests"][case].items()
                           for hash_ in hashes)
        if Counter((row["route"],row["request_sha256"]) for row in rows) != expected:
            return unverified("BUSINESS_REQUEST_MISMATCH"), ()
        payload = {"status":status,"observation_sha256":observed}
        # The same Core verifier used by deployed design states validates the actual
        # material, source-bound document, per-member identities and both phase probes.
        proof = {"binding_sha256":inputs.digest(context), "payload_sha256":inputs.digest(payload),
                 "capture_id":context["challenge"], "document_url_sha256":packet["document_url_sha256"],
                 "target_url_sha256":packet["document_url_sha256"],
                 "responses":[{k:v for k,v in row.items() if k!="challenge"} for row in rows]}
        attribution = design_state_service.verify({"binding":context,"deployment":proof,"payload":payload},
                                                 self.binding,audit)
        keys = attribution.pop("_transaction_keys")
        return {"status":"UNVERIFIED" if status=="SKIP" else status, "code":_VERDICTS[status],
                "observed":"The trusted checker reported "+status+" for the verified business transaction.",
                "evidence":"sha256:"+receipt["packet_sha256"], "business_attribution":attribution,
                "observation_sha256":observed}, keys

    def score(self, report, audit, *, exit_code=0):
        by_case = defaultdict(list)
        try:
            inputs.fields(report,("cases",))
            rows = report["cases"]
            if not isinstance(rows,list) or len(rows)>2*len(self.requested):
                raise ValueError("Invalid business report inventory.")
            for row in rows:
                case = row["id"]
                if case not in self.request["cases"]:
                    raise ValueError("The checker returned an unselected case.")
                by_case[case].append(row)
        except _BAD:
            return {case:unverified("INVALID_REPORT") for case in self.requested}
        result, owners = {}, defaultdict(set)
        for case in self.requested:
            if case not in self.request["cases"]:
                result[case] = unverified("BUSINESS_COMPONENT_BEFORE_UNVERIFIED")
                continue
            if len(by_case[case])!=1:
                result[case] = unverified("AMBIGUOUS_CASE" if by_case[case] else "CASE_MISSING")
                continue
            try:
                row, keys = self._score_one(case,by_case[case][0],audit)
                for key in keys:
                    owners[key].add(case)
                result[case] = unverified("CHECKER_EXIT") if exit_code else row
            except design_states._ProofError as exc:
                codes = {"STATE_RESPONSE_REPLAY":"BUSINESS_RESPONSE_REPLAY",
                         "STATE_COMPONENT_BEFORE_UNVERIFIED":"BUSINESS_COMPONENT_BEFORE_UNVERIFIED",
                         "STATE_COMPONENT_AFTER_UNVERIFIED":"BUSINESS_COMPONENT_AFTER_UNVERIFIED",
                         "STATE_REQUEST_BINDING_MISMATCH":"BUSINESS_REQUEST_MISMATCH"}
                result[case] = unverified(codes.get(exc.args[0],"BUSINESS_COMPONENT_UNVERIFIED"))
            except _BAD:
                result[case] = unverified("BUSINESS_EVIDENCE_UNVERIFIED")
        for users in owners.values():
            if len(users)>1:
                for case in users:
                    result[case] = unverified("BUSINESS_RESPONSE_REPLAY")
        return result
