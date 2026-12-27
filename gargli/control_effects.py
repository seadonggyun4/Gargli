"""Ordered, case-bound control inputs and business effects from a reviewed observer."""
import base64
import hashlib
import json
import re
from urllib.parse import urlsplit

from . import inputs

_HEX = re.compile(r"[0-9a-f]{64}")
_LIMIT = 256 * 1024
_ROLES = {"button", "checkbox", "textbox"}
_PROPS = {"value", "text", "count", "checked", "visible", "focused", "disabled"}
_EMPTY = hashlib.sha256(b"").hexdigest()


def _digest(value):
    if not isinstance(value, str) or not _HEX.fullmatch(value):
        raise ValueError("Expected a SHA-256 digest for control evidence.")
    return value


def _text(value, *, empty=False):
    if not isinstance(value, str) or (not empty and not value.strip()) or len(value) > 512 or "\0" in value:
        raise ValueError("Expected a bounded, exact workflow string.")
    return value


def _value(value):
    if type(value) not in (str, int, bool, type(None)) or isinstance(value, str) and len(value) > 512:
        raise ValueError("Expected a scalar workflow value.")


def _target(value):
    if value == "self":
        return
    inputs.fields(value, ("selector", "position", "role", "name"))
    _text(value["selector"])
    _text(value["name"], empty=True)
    if value["role"] not in _ROLES or type(value["position"]) is not int or not 1 <= value["position"] <= 512:
        raise ValueError("Auxiliary input must identify an exact reviewed widget.")


def _response(step):
    fields = step["fields"]
    url = _text(step["url"])
    route = urlsplit(url)
    if (step["method"] not in ("GET","POST","PUT","PATCH","DELETE") or route.scheme not in ("http","https")
            or not route.hostname or route.username is not None or route.password is not None or route.fragment
            or type(step["status"]) is not int or not 100 <= step["status"] <= 599
            or not isinstance(fields,dict) or not 0 <= len(fields) <= 16):
        raise ValueError("Invalid reviewed business response.")
    _digest(step["request_body_sha256"])
    if step["method"] == "GET" and step["request_body_sha256"] != _EMPTY:
        raise ValueError("An observed readback requires GET with an empty request body.")
    if "sse_event" in step and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", _text(step["sse_event"])):
        raise ValueError("Invalid terminal event name.")
    for pointer, value in fields.items():
        if not _text(pointer).startswith("/") or re.search(r"~(?![01])", pointer):
            raise ValueError("A response assertion requires an exact JSON pointer.")
        _value(value)


def validate(side):
    """Only the specific control in the registered screen can acquire these semantics."""
    inputs.fields(side, ("selector","position","role","name","visible_text","kind","workflow"))
    spec = side["workflow"]
    inputs.fields(spec, ("initial","disabled","steps"))
    role = side["role"]
    initial = spec["initial"]
    if (role not in _ROLES or type(spec["disabled"]) is not bool
            or (role == "checkbox" and type(initial) is not bool)
            or (role == "button" and initial is not None)
            or (role == "textbox" and not isinstance(initial,str))):
        raise ValueError("Invalid initial value or role for a reviewed control.")
    _value(initial)
    steps = spec["steps"]
    if not isinstance(steps,list) or not 1 <= len(steps) <= 48:
        raise ValueError("A reviewed workflow needs 1–48 ordered observations.")
    first_input = None
    locked = False
    for step in steps:
        if not isinstance(step,dict):
            raise ValueError("Invalid workflow step.")
        kind = step.get("kind")
        if kind in ("press","type"):
            inputs.fields(step, ("kind","target","key" if kind == "press" else "text"))
            target = step["target"]
            _target(target)
            actual_role = role if target == "self" else target["role"]
            if kind == "type":
                if actual_role != "textbox":
                    raise ValueError("Only a registered textbox can receive text.")
                _text(step["text"])
            elif step["key"] not in ("Tab","Space","Enter","Escape"):
                raise ValueError("Expected an exact supported key.")
            if first_input is None:
                first_input = step
        elif kind == "observe":
            inputs.fields(step, ("kind","selector","property","value"))
            _text(step["selector"])
            prop, value = step["property"],step["value"]
            if (prop not in _PROPS or type(value) is not
                    (int if prop=="count" else str if prop in ("value","text") else bool)):
                raise ValueError("Invalid typed DOM observation.")
            _value(value)
        elif kind == "response":
            inputs.fields(step, ("kind","method","url","status","request_body_sha256","fields"), ("sse_event",))
            _response(step)
        elif kind == "lock":
            inputs.fields(step, ("kind",))
            if locked:
                raise ValueError("A locked field has one editing probe.")
            locked = True
        else:
            raise ValueError("Unsupported workflow step.")
    if spec["disabled"]:
        if first_input or not locked:
            raise ValueError("A disabled workflow requires a lock probe and no successful input.")
    elif (locked or first_input is None or first_input["target"] != "self" or
            role == "checkbox" and first_input.get("key") != "Space" or
            role == "textbox" and first_input["kind"] != "type" or
            role == "button" and first_input.get("key") not in ("Space","Enter")):
        raise ValueError("An enabled workflow must start its inputs on the registered widget.")
    if not any(step["kind"] in ("observe","response","lock") for step in steps):
        raise ValueError("Physical input requires independently observed effects.")


def stamp(binding, side, control_id, spec):
    if not isinstance(binding,dict) or not _digest(binding.get("nonce")) or side not in ("reference","target"):
        raise ValueError("Workflow requires the current screen and invocation.")
    return inputs.digest(["control-workflow-v1",binding,side,control_id,spec])


def collect(context, spec, observe):
    """Run a trusted observer's initial read and each approved step once, in order.

    The observer owns the physical input, DOM observations and response interception.
    It must abort on an unsafe/missing precondition. No network client is started here.
    """
    initial = observe({"kind":"initial"})
    events = []
    if inputs.digest(initial) == inputs.digest(spec["workflow"]["initial"]):
        for expected in spec["workflow"]["steps"]:
            # Supply action inputs and observation selectors only. Expected scores,
            # stored values and response contents are checked here after measurement.
            kind = expected["kind"]
            if kind == "observe":
                query = {field:expected[field] for field in ("kind","selector","property")}
            elif kind == "response":
                query = {field:expected[field] for field in ("kind","method","url")}
            else:
                query = dict(expected)
            actual = observe(query)
            events.append(actual)
            if not _event_matches(expected,actual,spec["workflow"]["initial"]):
                break
    return {"kind":"workflow","binding_sha256":stamp(context["binding"],context["side"],context["control_id"],spec),
            "initial":initial,"events":events}


def response_event(response, *, event_id, receipt_sha256):
    """Read an already observed browser response. Never issue a replacement request."""
    _digest(event_id)
    _digest(receipt_sha256)
    raw = response.body()
    if not isinstance(raw, bytes) or len(raw) > _LIMIT:
        raise ValueError("Expected bounded, original business response bytes.")
    request = response.request
    body = request.post_data_buffer
    if body is not None and not isinstance(body,bytes):
        raise ValueError("Original business request bytes are unavailable.")
    return {"kind":"response", "event_id":event_id, "receipt_sha256":receipt_sha256,
            "method":request.method, "url":response.url, "status":response.status,
            "request_body_sha256":hashlib.sha256(body or b"").hexdigest(),
            "body":base64.b64encode(raw).decode("ascii")}


def _json(data):
    return json.loads(data, object_pairs_hook=inputs._unique, parse_constant=inputs.invalid_constant)


def _payload(raw, event_name):
    if event_name is None:
        return _json(raw)
    matches = []
    for block in raw.decode("utf-8-sig").replace("\r\n","\n").replace("\r","\n").split("\n\n"):
        name, lines = "", []
        for row in block.split("\n"):
            key, _, value = row.partition(":")
            value = value.removeprefix(" ")
            if key == "event":
                name = value
            if key == "data":
                lines.append(value)
        if name == event_name and lines:
            matches.append("\n".join(lines))
    if len(matches) != 1:
        raise ValueError("The response did not contain one reviewed terminal event.")
    return _json(matches[0])


def _matches_pointer(document, pointer, value):
    for part in pointer[1:].split("/"):
        key = part.replace("~1","/").replace("~0","~")
        if isinstance(document,dict) and key in document:
            document = document[key]
        elif isinstance(document,list) and re.fullmatch(r"(0|[1-9][0-9]{0,8})", key) and int(key) < len(document):
            document = document[int(key)]
        else:
            return False
    return type(document) is type(value) and document == value


def decoded_body(event):
    data = event["body"]
    if not isinstance(data,str) or len(data) > 4*((_LIMIT+2)//3):
        raise ValueError("Oversize business response.")
    raw = base64.b64decode(data, validate=True)
    if len(raw) > _LIMIT:
        raise ValueError("Oversize business response.")
    return raw


def _event_matches(step,event,initial):
    kind = step["kind"]
    if not isinstance(event,dict) or event.get("kind") != kind:
        raise ValueError("The required workflow event is missing or out of order.")
    common = ("kind","event_id")
    _digest(event.get("event_id"))
    if kind=="response":
        fields=("method","url","status","request_body_sha256")
        inputs.fields(event,(*common,*fields,"receipt_sha256","body"))
        _digest(event["receipt_sha256"])
        _digest(event["request_body_sha256"])
        raw=decoded_body(event)
        if type(event["status"]) is not int or not isinstance(event["url"], str) or not isinstance(event["method"], str):
            raise ValueError("Missing observed request method, URL or HTTP status.")
        if any(event[k] != step[k] for k in fields):
            return False
        if not step["fields"] and "sse_event" not in step:
            return True
        document=_payload(raw,step.get("sse_event"))
        return all(_matches_pointer(document, k, v) for k,v in step["fields"].items())
    if kind in ("type","press"):
        field = "key" if kind=="press" else "text"
        inputs.fields(event,(*common,"trusted","target",field))
        if type(event["trusted"]) is not bool:
            raise ValueError("The input observer did not attest the input's origin.")
        _target(event["target"])
        return event["trusted"] and inputs.digest(event["target"])==inputs.digest(step["target"]) and event[field]==step[field]
    if kind == "observe":
        fields=("selector","property","value")
        inputs.fields(event,(*common,*fields))
        _value(event["value"])
        return all(inputs.digest(event[k])==inputs.digest(step[k]) for k in fields)
    inputs.fields(event,(*common,"attempted","disabled","tab_reached","before","after","write_count"))
    if (any(type(event[k]) is not bool for k in ("attempted","disabled","tab_reached"))
            or type(event["write_count"]) is not int or event["write_count"] < 0):
        raise ValueError("Missing lock trial or count of observed state-changing requests.")
    return (event["attempted"] and event["disabled"] and not event["tab_reached"] and event["write_count"]==0
            and inputs.digest(event["before"])==inputs.digest(initial)==inputs.digest(event["after"]))


def transaction_keys(proof):
    keys = set()
    for event in proof["events"]:
        tokens = ["workflow-event:"+_digest(event["event_id"])]
        if event.get("kind")=="response":
            tokens.append("workflow-response:"+_digest(event["receipt_sha256"]))
        for token in tokens:
            if token in keys:
                raise ValueError("A workflow event or response was consumed twice.")
            keys.add(token)
    return keys


def verify(binding, side, control_id, spec, proof):
    inputs.fields(proof, ("kind","binding_sha256","initial","events"))
    if proof["kind"]!="workflow" or proof["binding_sha256"] != stamp(binding,side,control_id,spec):
        raise ValueError("The control proof belongs to a different state, side or workflow.")
    fixed=spec["workflow"]
    events=proof["events"]
    if not isinstance(events,list) or len(events)>len(fixed["steps"]):
        raise ValueError("Unexpected workflow evidence count.")
    transaction_keys(proof)
    _value(proof["initial"])
    if inputs.digest(proof["initial"])!=inputs.digest(fixed["initial"]):
        if events:
            raise ValueError("A workflow acted after its initial state differed.")
        return ["initial_value"]
    for index,step in enumerate(fixed["steps"]):
        if index>=len(events):
            raise ValueError("The workflow has an unobserved required step.")
        if not _event_matches(step,events[index],fixed["initial"]):
            return [f"workflow_step_{index+1}_{step['kind']}"]
    return []
