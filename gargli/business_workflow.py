"""Ordered, authenticated business observations within one registered requirement."""
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import secrets

from . import business_evidence, business_live, design_components, design_state_service, inputs

PURPOSE = "business-cases-v2"
SCHEMA = "gargli-business-v2"
PACKET_LIMIT = 512 * 1024
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def _name(value):
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise ValueError("Expected a bounded workflow identifier.")
    return value


def actor_fingerprint(role, jurisdiction):
    """Pin the independently verified role and jurisdiction, not a login credential."""
    if not all(isinstance(x,str) and x.strip() and len(x)<=256 for x in (role,jurisdiction)):
        raise ValueError("Expected nonempty role and jurisdiction identifiers.")
    return inputs.digest([PURPOSE,"actor",role,jurisdiction])


def value_fingerprint(value):
    """Hash a bounded JSON observation without storing its value."""
    pending = [(value, 0)]
    visited = 0
    while pending:
        v, depth = pending.pop()
        visited += 1
        if visited>4096 or depth>8:
            raise ValueError("Business value exceeds its structural budget.")
        if type(v) is dict:
            if len(v)>64 or not all(isinstance(k,str) and len(k)<=128 for k in v):
                raise ValueError("Invalid observed business fields.")
            pending.extend((item,depth+1) for item in v.values())
        elif type(v) is list:
            if len(v)>1024:
                raise ValueError("Business list exceeds its observation budget.")
            pending.extend((item,depth+1) for item in v)
        elif type(v) is str:
            if len(v)>2048:
                raise ValueError("Business text exceeds its observation budget.")
        elif not (v is None or type(v) is bool or type(v) is int and abs(v)<=2**53-1
                  or type(v) is float and math.isfinite(v)):
            raise ValueError("Expected a finite JSON business value.")
    if len(json.dumps(value,ensure_ascii=True))>256*1024:
        raise ValueError("Business value exceeds its serialized observation budget.")
    return inputs.digest([PURPOSE,"value",value])


def validate(definition):
    workflows = definition.get("workflows")
    requests = definition["required_requests"]
    routes = definition["routes"]
    if not isinstance(workflows,dict) or workflows.keys()!=requests.keys():
        raise ValueError("Every workflow case needs its own reviewed steps.")
    for case,work in workflows.items():
        inputs.fields(work,("steps","comparisons"))
        steps, comparisons = work["steps"],work["comparisons"]
        if not isinstance(steps,list) or not 1<=len(steps)<=64 or not isinstance(comparisons,list) or len(comparisons)>64:
            raise ValueError("A workflow requires 1–64 ordered steps and at most 64 comparisons.")
        sessions, step_ids, fields, checked = {},set(),set(),set()
        covered = {route:set() for route in requests[case]}
        previous = None
        total = 0
        for step in steps:
            inputs.fields(step,("id","session","actor_sha256","identity_route","requests","fields","expected"))
            sid, session = _name(step["id"]),_name(step["session"])
            actor, material = step["actor_sha256"], step["requests"]
            if (sid in step_ids or not design_components.digest(actor) or
                    session in sessions and (session!=previous or sessions[session]!=actor)):
                raise ValueError("A workflow needs distinct steps and contiguous, actor-bound sessions.")
            if (not isinstance(material,dict) or not material or not material.keys()<=requests[case].keys()
                    or not isinstance(step["identity_route"],str) or step["identity_route"] not in material):
                raise ValueError("Each step needs a frozen request that authenticates its session.")
            documents = 0
            source_member = False
            for route, digests in material.items():
                if (not isinstance(digests,list) or not digests or len(digests)>64
                        or not all(design_components.digest(d) for d in digests) or len(set(digests))!=len(digests)
                        or not set(digests)<=set(requests[case][route])):
                    raise ValueError("Each request occurrence must be independently frozen within its step.")
                total += len(digests)
                if routes[route]["resource_types"]==["document"]:
                    documents += len(digests)
                source_member |= definition["members"][routes[route]["member"]]["snapshot"]==definition["target_snapshot"]
                covered[route].update(digests)
            entering = session!=previous
            if documents!=int(entering) or entering and not source_member:
                raise ValueError("Start each session on one source-bound scene and retain its document for later steps.")
            names, expected = step["fields"],step["expected"]
            if (not isinstance(names,list) or not 1<=len(names)<=16 or len({_name(k) for k in names})!=len(names)
                    or not isinstance(expected,dict) or not expected.keys()<=set(names)
                    or not all(design_components.digest(v) for v in expected.values())):
                raise ValueError("Expected reviewed field names and independent expected value digests.")
            fields.update((sid,k) for k in names)
            checked.update((sid,k) for k in expected)
            sessions[session],previous = actor,session
            step_ids.add(sid)
        if total>64 or not checked or any(covered[k]!=set(v) for k,v in requests[case].items()):
            raise ValueError("Workflows need complete request coverage, a fixed expectation, and at most 64 transactions.")
        seen = set()
        for relation in comparisons:
            inputs.fields(relation,("left","op","right"))
            ends = []
            for key in ("left","right"):
                ref = relation[key]
                if (not isinstance(ref,list) or len(ref)!=2 or not all(isinstance(x,str) for x in ref)
                        or tuple(ref) not in fields):
                    raise ValueError("A comparison references an unknown observation.")
                ends.append(tuple(ref))
            pair = frozenset(ends)
            if len(pair)!=2 or pair in seen or relation["op"] not in ("same","different"):
                raise ValueError("Expected one non-tautological relation per pair of observed fields.")
            checked.update(pair)
            seen.add(pair)
        if fields!=checked:
            raise ValueError("Every observed workflow field needs a frozen expectation or comparison.")


def prepare(work):
    return [{**{k:s[k] for k in ("id","session","actor_sha256","identity_route","requests","fields")},
             "challenge":secrets.token_hex(32)} for s in work["steps"]]


def _session_from_rows(step, rows):
    principals = {(row.get("actor_sha256"),row.get("session_sha256")) for row in rows
                  if row.get("route")==step["identity_route"]}
    if len(principals)!=1:
        raise ValueError("Missing or inconsistent session authority.")
    actor,session = principals.pop()
    if actor!=step["actor_sha256"] or not design_components.digest(session):
        raise ValueError("Wrong authenticated actor, jurisdiction or session.")
    return session


def _check_session(sessions, label, actual):
    if sessions.get(label,actual)!=actual or any(k!=label and v==actual for k,v in sessions.items()):
        raise ValueError("A session changed or was reused across independent workflow contexts.")
    sessions[label]=actual


def _publish(request,case,stages):
    packet = {"binding":business_evidence._context(request,case),"stages":stages}
    data = json.dumps(packet,sort_keys=True,ensure_ascii=True,separators=(",",":")).encode()
    if len(data)>PACKET_LIMIT:
        raise ValueError("Workflow evidence exceeds the per-case budget.")
    with (Path(request["evidence_root"])/business_evidence._filename(case)).open("xb") as handle:
        handle.write(data)
    return {"id":case,"status":"OBSERVED","packet_sha256":sha256(data).hexdigest()}


def score(batch,case,packet,packet_sha,audit):
    context=business_evidence._context(batch.request,case)
    inputs.fields(packet,("binding","stages"))
    if packet["binding"]!=context:
        return business_evidence.unverified("BUSINESS_CASE_BINDING_MISMATCH"),()
    plan=batch.definition["workflows"][case]
    live_steps=batch.request["workflows"][case]
    stages=packet["stages"]
    if not isinstance(stages,list) or len(stages)!=len(live_steps):
        return business_evidence.unverified("WORKFLOW_STEP_MISSING"),()
    sessions,measured,observations,rows,failed = {},{},{},[],[]
    last_session,doc_url = None,None
    for frozen,live,stage in zip(plan["steps"],live_steps,stages,strict=True):
        inputs.fields(stage,("id","challenge","document_url_sha256","values","responses"))
        sid,session=frozen["id"],frozen["session"]
        if stage["id"]!=sid or stage["challenge"]!=live["challenge"]:
            return business_evidence.unverified("WORKFLOW_STEP_BINDING_MISMATCH"),()
        material,values=stage["responses"],stage["values"]
        if (not isinstance(material,list) or not 1<=len(material)<=64 or not isinstance(values,dict)
                or set(values)!=set(frozen["fields"]) or not all(design_components.digest(v) for v in values.values())):
            return business_evidence.unverified("WORKFLOW_EVIDENCE_UNVERIFIED"),()
        expected=Counter((k,h) for k,hashes in frozen["requests"].items() for h in hashes)
        if Counter((r["route"],r["request_sha256"]) for r in material)!=expected:
            return business_evidence.unverified("BUSINESS_REQUEST_MISMATCH"),()
        if any(r.get("challenge")!=live["challenge"] for r in material):
            return business_evidence.unverified("BUSINESS_RESPONSE_REPLAY"),()
        try:
            _check_session(sessions,session,_session_from_rows(frozen,material))
        except ValueError:
            return business_evidence.unverified("WORKFLOW_SESSION_UNVERIFIED"),()
        entering=session!=last_session
        documents=[r for r in material if r["resource_type"]=="document"]
        if entering:
            if len(documents)!=1 or any(r["method"] not in ("GET","HEAD") for r in material):
                return business_evidence.unverified("WORKFLOW_DOCUMENT_UNVERIFIED"),()
            doc_url=documents[0]["url_sha256"]
        elif documents:
            return business_evidence.unverified("WORKFLOW_DOCUMENT_UNVERIFIED"),()
        if stage["document_url_sha256"]!=doc_url:
            return business_evidence.unverified("WORKFLOW_DOCUMENT_UNVERIFIED"),()
        last_session=session
        for r in material:
            extra={"challenge"}
            if r["route"]==frozen["identity_route"]:
                extra.update(("session_sha256","actor_sha256"))
            rows.append({k:v for k,v in r.items() if k not in extra})
        observations[sid]=inputs.digest(values)
        measured.update(((sid,k),v) for k,v in values.items())
        failed.extend({"step":sid,"field":k} for k,v in frozen["expected"].items() if values[k]!=v)
    for r in plan["comparisons"]:
        if (measured[tuple(r["left"])]==measured[tuple(r["right"])])!=(r["op"]=="same"):
            failed.append({"left":r["left"],"op":r["op"],"right":r["right"]})
    payload={"steps":observations}
    proof={"binding_sha256":inputs.digest(context),"payload_sha256":inputs.digest(payload),
           "capture_id":context["challenge"],"target_url_sha256":doc_url,"document_url_sha256":doc_url,
           "responses":rows}
    audit_result=design_state_service.verify({"binding":context,"payload":payload,"deployment":proof},
                                              batch.binding,audit)
    keys=audit_result.pop("_transaction_keys")
    return {"status":"FAIL" if failed else "PASS","code":"CASE_FAILED" if failed else "CASE_PASSED",
            "observed":f"Verified {len(stages)} ordered business observations; {len(failed)} failed assertions.",
            "evidence":"sha256:"+packet_sha,"workflow":{"steps":list(observations),"failed":failed},
            "business_attribution":audit_result},keys


def capture(request,case_id,*,new_context,perform,observe,verify_response):
    """Observe a whole reviewed workflow. Each new_context(session) is private to this call.

    perform(page, step_id, challenge) sets up the issuer's per-step correlation and
    executes only that step's reviewed user action. It waits for completion. Read
    actual JSON values in observe(page, step_id). The identity route's independent
    verify_response(response, challenge) receipt must additionally authenticate
    actor_sha256 (role and jurisdiction) and session_sha256 (opaque session identity).
    No raw observations, credentials, bodies or URLs are written to the packet.
    """
    from contextlib import ExitStack
    from urllib.parse import urldefrag
    if request.get("schema")!=SCHEMA or case_id not in request.get("workflows",{}):
        raise ValueError("A v2 case with an operator-frozen workflow is required.")
    current = previous = None
    contexts, sessions, stages = set(),{},[]
    remaining = 64*1024**2
    outside=[]
    def inactive(route):
        outside.append(True)
        route.abort("blockedbyclient")

    try:
        with ExitStack() as owner:
            for step in request["workflows"][case_id]:
                label,sid,challenge=step["session"],step["id"],step["challenge"]
                if current!=label:
                    owner.close()
                    ctx=new_context(label)
                    if ctx in contexts or ctx.pages or ctx.service_workers:
                        raise ValueError("A different role needs a fresh, independently authenticated context.")
                    contexts.add(ctx)
                    owner.callback(ctx.close)
                    page=ctx.new_page()
                    ctx.route("**/*",inactive)
                    page.route("**/*",inactive)
                    current,previous=label,None
                if outside:
                    raise ValueError("Unexpected network activity between workflow steps.")
                routes={key:request["routes"][key] for key in step["requests"]}

                def authenticate(response,route):
                    receipt=verify_response(response,challenge)
                    keys=("service_identity","body_sha256","receipt_sha256","challenge")
                    actor_keys=("actor_sha256","session_sha256") if route==step["identity_route"] else ()
                    inputs.fields(receipt,(*keys,*actor_keys))
                    if receipt["challenge"]!=challenge:
                        raise ValueError("A workflow receipt did not authenticate this step.")
                    authority={k:receipt[k] for k in actor_keys}
                    if authority:
                        if authority["actor_sha256"]!=step["actor_sha256"] or not design_components.digest(
                                authority["session_sha256"]):
                            raise ValueError("The issuer authenticated a different role or jurisdiction.")
                        _check_session(sessions,label,authority["session_sha256"])
                    return {k:receipt[k] for k in keys if k!="challenge"},authority

                values,rows,url,size=business_live._transactions(
                    page,routes,step["requests"],challenge,lambda:perform(page,sid,challenge),
                    lambda:observe(page,sid),authenticate,previous=previous,workflow=True,byte_budget=remaining)
                remaining-=size
                if outside or not isinstance(values,dict) or values.keys()!=set(step["fields"]):
                    raise ValueError("Incomplete workflow result.")
                _check_session(sessions,label,_session_from_rows(step,rows))
                if previous is None:
                    handle=page.locator("html").element_handle()
                    if not handle:
                        raise ValueError("No workflow document to retain.")
                    previous=url,handle
                stages.append({"id":sid,"challenge":challenge,
                               "document_url_sha256":sha256(urldefrag(url).url.encode()).hexdigest(),
                               "values":{k:value_fingerprint(v) for k,v in values.items()},"responses":rows})
        return _publish(request,case_id,stages)
    except Exception:
        raise ValueError("The authenticated workflow could not be observed completely.") from None
