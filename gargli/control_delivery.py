"""Attribute the source document and the traffic caused by a single reviewed navigation."""
from collections import Counter
from hashlib import sha256

from . import control_effects, design_components, inputs


def _url_hash(url):
    return sha256(url.encode()).hexdigest()


def validate(definition):
    navigation = definition["navigation"]
    if not isinstance(navigation, dict) or not navigation or not navigation.keys() <= definition["required_routes"].keys():
        raise ValueError("Expected navigation proofs for registered screen states.")
    routes = definition["routes"]
    for child, plan in navigation.items():
        inputs.fields(plan, ("control", "source_documents", "arrivals"))
        inputs.word(plan["control"])
        allowed = definition["required_routes"][child]
        documents = plan["source_documents"]
        if (not isinstance(documents, list) or not 1 <= len(documents) <= 2
                or any(not isinstance(name, str) or name not in allowed or
                       routes[name]["resource_types"] != ["document"] for name in documents)
                or len(set(documents)) != len(documents)):
            raise ValueError("Select the original document or its ordered opener/preview documents.")
        arrival = plan["arrivals"]
        if not isinstance(arrival, dict) or not arrival or not arrival.keys() <= set(allowed):
            raise ValueError("Arrival transactions must belong to this state.")
        for route, pinned in arrival.items():
            reviewed = definition.get("required_requests", {}).get(child, {}).get(route, [])
            if (not isinstance(pinned, list) or not pinned or len(pinned) > 64
                    or any(not design_components.digest(fp) or fp not in reviewed for fp in pinned)
                    or len(pinned) != len(set(pinned))):
                raise ValueError("Each arrival needs its independently reviewed, exact request fingerprint.")
        if not any(routes[name]["resource_types"][0] in {"document", "fetch", "xhr"} for name in arrival):
            raise ValueError("An arrival must include its actual business response.")


def register(cases, definition):
    plans = definition.get("navigation", {})
    selected = {}
    for case in cases:
        for control in case.get("control_contracts", []):
            outcome = control["target"].get("outcome", {})
            if outcome.get("kind") == "navigation":
                selected[case["id"]] = control["id"]
                plan = plans.get(case["id"], {})
                arrival_docs = sum(len(values) for key, values in plan.get("arrivals", {}).items()
                                   if definition["routes"][key]["resource_types"] == ["document"])
                if arrival_docs != (1 if outcome["mode"] == "document" else 0):
                    raise ValueError("A reviewed document navigation needs one arrival document; an SPA uses its original document.")
    if {case: plan["control"] for case, plan in plans.items()} != selected:
        raise ValueError("Bind every reviewed navigation to its own state, control and live arrival responses.")


class NavigationWindow:
    def __init__(self, page, started):
        self.page = page
        self.started = started
        self.source_url = page.url
        self.start = self.end = None
        self.navigations = 0

    def begin(self, page):
        if page != self.page or self.start is not None or page.url != self.source_url:
            raise ValueError("Navigation must start at the observed control's document.")
        self.start = len(self.started)

    def finish(self, page):
        if page != self.page or self.start is None or self.end is not None:
            raise ValueError("Unexpected end of a reviewed navigation.")
        self.end = len(self.started)

    def accepts(self, frame):
        if self.start is None or self.end is not None or frame != self.page.main_frame:
            return False
        self.navigations += 1
        return self.navigations == 1

    def evidence(self, plan, matches, witnesses, original_documents, pages):
        if self.start is None or self.end is None:
            raise ValueError("Missing trusted navigation action.")
        include = set(self.started[self.start:self.end])
        return {"control": plan["control"], "source_documents": [
                    witnesses[matches.index(original_documents[p])]["receipt_sha256"] for p in pages],
                "source_url_sha256": _url_hash(self.source_url),
                "landed_url_sha256": _url_hash(self.page.url),
                "arrivals": [row["receipt_sha256"] for response, row in zip(matches, witnesses, strict=True)
                             if response.request in include and response.frame == self.page.main_frame]}


def verify(plan, proof, payload, rows):
    """Require new, authenticated arrival responses and keep the original rendered document."""
    evidence = proof.get("reviewed_navigation")
    inputs.fields(evidence, ("control", "source_documents", "source_url_sha256", "landed_url_sha256", "arrivals"))
    samples = [sample for sample in payload["reviewed_controls"] if sample["id"] == plan["control"]]
    if len(samples) != 1 or not isinstance(samples[0].get("activation"), dict):
        raise ValueError("Missing native navigation outcome.")
    activation = samples[0]["activation"]
    if (activation.get("kind") != "navigation" or evidence["control"] != plan["control"]
            or evidence["source_url_sha256"] != activation["source_url_sha256"]
            or evidence["landed_url_sha256"] != activation["landed_url_sha256"]
            or evidence["landed_url_sha256"] != proof["target_url_sha256"]):
        raise ValueError("Navigation and deployment observations refer to different actions.")
    by_receipt = {row["receipt_sha256"]: row for row in rows}
    source = [by_receipt[key] for key in evidence["source_documents"]]
    if ([row["route"] for row in source] != plan["source_documents"] or
            any(row["resource_type"] != "document" for row in source)
            or source[-1]["url_sha256"] != proof["document_url_sha256"]):
        raise ValueError("The starting document did not supply the reviewed screen.")
    arrivals = [by_receipt[key] for key in evidence["arrivals"]]
    expected = Counter((route, fp) for route, values in plan["arrivals"].items() for fp in values)
    if (len(set(evidence["arrivals"])) != len(arrivals)
            or set(evidence["arrivals"]) & set(evidence["source_documents"])
            or Counter((r["route"], r["request_sha256"]) for r in arrivals) != expected):
        raise ValueError("Missing independent arrival transactions.")
    all_docs = {r["receipt_sha256"] for r in rows if r["resource_type"] == "document"}
    landed_docs = [r for r in arrivals if r["resource_type"] == "document"]
    if (all_docs != set(evidence["source_documents"]) | {r["receipt_sha256"] for r in landed_docs}
            or len(landed_docs) != (1 if activation["mode"] == "document" else 0)
            or (landed_docs and landed_docs[0]["url_sha256"] != activation["landed_document_url_sha256"])
            or activation["mode"] not in ("spa", "document")):
        raise ValueError("The captured documents do not match the approved navigation mode.")
    return {"control": plan["control"], "source_documents": evidence["source_documents"],
            "arrivals": evidence["arrivals"], "landed_url_sha256": evidence["landed_url_sha256"]}


def verify_prints(payload, starting_document):
    for sample in payload.get("reviewed_controls", ()):
        action = sample.get("activation")
        if isinstance(action, dict) and action.get("kind") == "print_job":
            print_proof = action["proof"]
            if (print_proof["document_url_sha256"] != starting_document["url_sha256"] or
                    print_proof["service_receipt_sha256"] != starting_document["receipt_sha256"]):
                raise ValueError("The saved print job belongs to a different deployed preview transaction.")


def verify_workflow_responses(payload, rows):
    """Tie each reviewed business result to its own attributed browser transaction."""
    by_receipt = {row["receipt_sha256"]: (index, row) for index, row in enumerate(rows)}
    seen = set()
    for control in payload.get("reviewed_controls", ()):
        activation = control.get("activation") or {}
        if activation.get("kind") != "workflow":
            continue
        previous = -1
        for event in activation["events"]:
            if event["kind"] != "response":
                continue
            receipt = event["receipt_sha256"]
            index, row = by_receipt[receipt]
            if (index <= previous or receipt in seen or row["resource_type"] not in ("fetch", "xhr")
                    or row["method"] != event["method"] or row["status"] != event["status"]
                    or row["url_sha256"] != _url_hash(event["url"])
                    or row["request_body_sha256"] != event["request_body_sha256"]):
                raise ValueError("The workflow response does not match its reviewed network transaction.")
            actual = sha256(control_effects.decoded_body(event)).hexdigest()
            if row["body_sha256"] != actual:
                raise ValueError("The observed business values came from a different response body.")
            seen.add(receipt)
            previous = index
