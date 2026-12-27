"""Reviewed vectors of independent deployment observations for browser-based checks."""
from hashlib import sha256
from urllib.parse import urlsplit, urlunsplit

from . import inputs

KIND = "reviewed-component-set-v1"
BUSINESS = "business-cases-v1"
WORKFLOW = "business-cases-v2"
MATERIAL = {"document", "script", "image", "stylesheet", "font", "media", "xhr", "fetch"}


def digest(value):
    return isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def route_digest(url):
    if (not isinstance(url, str) or not url or len(url) > 8192 or "\\" in url
            or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url)):
        raise ValueError("Expected a bounded HTTP route.")
    parsed = urlsplit(url)
    port = parsed.port  # Validate the integer and range before selecting a route.
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.fragment or port == 0):
        raise ValueError("Expected a reviewed HTTP route.")
    path = parsed.path or "/"
    return sha256(urlunsplit((parsed.scheme, parsed.netloc, path, "", "")).encode()).hexdigest()


def validate(binding):
    from . import adapters

    inputs.fields(binding, ("environment", "probe_timeout_seconds", "component_set"))
    definition = binding["component_set"]
    purpose = definition.get("purpose") if isinstance(definition, dict) else None
    business = purpose in (BUSINESS, WORKFLOW)
    optional = ("required_requests", "purpose", "required_items") if business else ("required_requests", "navigation")
    if purpose == WORKFLOW:
        optional += ("workflows",)
    inputs.fields(definition, ("target_snapshot", "members", "routes", "required_routes"), optional)
    members, routes = definition["members"], definition["routes"]
    if (not digest(definition["target_snapshot"]) or not isinstance(members, dict)
            or not 2 <= len(members) <= 6 or not isinstance(routes, dict) or not 1 <= len(routes) <= 256):
        raise ValueError("Invalid component vector, target inventory or route count.")
    for name, identity in members.items():
        inputs.fields(identity, ("service", "environment", "deployment", "snapshot"), ("deployment_kind", "instance"))
        if (not adapters._matches(adapters.SERVICE_NAME, name) or identity["environment"] != binding["environment"]
                or ("instance" in identity) != ("deployment_kind" in identity)
                or adapters._identity_observation(identity, identity)["reason"] != "VERIFIED"):
            raise ValueError("Each component requires a valid identity in the reviewed environment.")
    if (len({v["service"] for v in members.values()}) != len(members)
            or not any(m["snapshot"] == definition["target_snapshot"] for m in members.values())):
        raise ValueError("Distinct observed services and a member bound to the submitted inventory are required.")
    covered = set()
    covered_members = set()
    for name, route in routes.items():
        inputs.fields(route, ("origin", "path", "resource_types", "member"))
        origin, path, types = route["origin"], route["path"], route["resource_types"]
        if not isinstance(origin, str) or not isinstance(route["member"], str):
            raise ValueError("Invalid component origin or member.")
        parts = urlsplit(origin)
        if (not adapters._matches(adapters.SERVICE_NAME, name) or not isinstance(path, str)
                or route["member"] not in members or not isinstance(origin, str)
                or not origin.isascii() or any(ch in origin for ch in "?#") or parts.path or parts.query or parts.fragment or not path.startswith("/")
                or path.startswith("//") or len(origin) + len(path) > 2048
                or any(ch in path for ch in "?#\\") or any(seg in (".", "..") for seg in path.split("/"))
                or not isinstance(types, list) or len(types) != 1
                or any(not isinstance(t, str) or t not in MATERIAL for t in types)):
            raise ValueError("A route needs one exact origin, pathname, member and finite response types.")
        group = {(route_digest(origin + path), t) for t in types}
        if covered & group or len(group) != len(types):
            raise ValueError("Component response routes must be unambiguous.")
        covered.update(group)
        covered_members.add(route["member"])
    required = definition["required_routes"]
    if (covered_members != set(members) or not isinstance(required, dict) or not 1 <= len(required) <= 256):
        raise ValueError("Every component needs at least one route and each case needs reviewed routes.")
    for case, keys in required.items():
        if (not isinstance(case, str) or not case or not isinstance(keys, list) or not 1 <= len(keys) <= 64
                or any(not isinstance(k, str) or k not in routes for k in keys) or len(keys) != len(set(keys))
                or not any("document" in routes[k]["resource_types"] for k in keys)
                or not any(members[routes[k]["member"]]["snapshot"] == definition["target_snapshot"] for k in keys)):
            raise ValueError("Each design case must witness its document and a source-bound component.")
    if "required_requests" in definition:
        requests = definition["required_requests"]
        if not isinstance(requests, dict) or not requests or not requests.keys() <= required.keys():
            raise ValueError("Request fingerprints must belong to registered design cases.")
        for case, by_route in requests.items():
            if not isinstance(by_route, dict) or not by_route or not by_route.keys() <= set(required[case]):
                raise ValueError("A fingerprint must belong to a route required for this case.")
            total = 0
            for digests in by_route.values():
                if (not isinstance(digests, list) or not 1 <= len(digests) <= 64 or
                        not all(digest(value) for value in digests) or len(digests) != len(set(digests))):
                    raise ValueError("Each reviewed request requires a unique lowercase SHA-256.")
                total += len(digests)
            if total > 64:
                raise ValueError("The request set exceeds the per-state material response budget.")
    if business:
        requests = definition.get("required_requests", {})
        if requests.keys() != required.keys() or any(
                set(requests[case]) != set(keys) for case, keys in required.items()):
            raise ValueError("Business cases require an exact request fingerprint for every required route.")
        for case, keys in required.items():
            inputs.word(case)
            if len({routes[key]["member"] for key in keys}) < 2:
                raise ValueError("Each multi-service business case must require routes from at least two members.")
        if "required_items" in definition:
            items = definition["required_items"]
            if (not isinstance(items, dict) or items.keys() != required.keys()
                    or len({inputs.word(item) for item in items.values()}) != len(required)):
                raise ValueError("required_items must map every business case to a unique checklist item ID.")
        if purpose == WORKFLOW:
            from . import business_workflow

            business_workflow.validate(definition)
    elif "navigation" in definition:
        from . import control_delivery

        control_delivery.validate(definition)


def business_cases(spec):
    definition = spec.get("service_binding", {}).get("component_set", {})
    return definition if definition.get("purpose") in (BUSINESS, WORKFLOW) else None


def check_business_items(specs, items):
    """A caller cannot change which reviewed business cases must be observed or count one twice."""
    for checker, spec in specs.items():
        definition = business_cases(spec)
        if not definition:
            continue
        expected = definition.get("required_items")
        if expected is None:
            expected = {case: case for case in definition["required_routes"]}
        selected = [item for item in items if item["checker"] == checker]
        if (len(selected) != len(expected)
                or {item["case"]: item["id"] for item in selected} != expected):
            raise ValueError("Register exactly the business case and item IDs in the reviewed component set.")


def expected(binding, snapshot):
    definition = binding["component_set"]
    return {"kind": KIND, "environment": binding["environment"], "snapshot": snapshot,
            "definition_sha256": inputs.digest(definition), "members": definition["members"]}


def observe(expected, actual):
    from . import adapters

    if not isinstance(actual, dict) or set(actual) != set(expected["members"]):
        return {"reason": "INVALID_IDENTITY", "members": {}}
    rows = {k: adapters._identity_observation(actual[k], identity)
            for k, identity in expected["members"].items()}
    reason = "VERIFIED" if all(r["reason"] == "VERIFIED" for r in rows.values()) else "COMPONENT_UNVERIFIED"
    return {"reason": reason, "members": rows}


def issue(expected, audit, after=False):
    from . import adapters

    errors = [adapters._binding_issue(expected["members"][k], row, after=after)
              for k, row in audit.get("members", {}).items()]
    for code in ("SERVICE_SNAPSHOT_CHANGED", "SERVICE_SNAPSHOT_INSTANCE_CHANGED", "SERVICE_SNAPSHOT_MISMATCH"):
        if code in errors:
            return code
    return "SERVICE_SNAPSHOT_UNVERIFIED"


def match(routes, address, resource_type):
    matches = [key for key, route in routes.items()
               if resource_type in route["resource_types"] and route_digest(route["origin"] + route["path"]) == address]
    if len(matches) != 1:
        raise ValueError("The response does not belong to one selected component route.")
    return matches[0]


class RequestMismatch(ValueError):
    """This state did not observe its frozen set of HTTP requests."""


def witnesses(definition, case_id, rows, document_hash, *, request_fingerprints=None):
    from . import adapters

    if (not isinstance(case_id, str) or case_id not in definition["required_routes"] or not isinstance(rows, list)
            or not 1 <= len(rows) <= 64 or not digest(document_hash)):
        raise ValueError("Missing bounded component evidence.")
    seen = set()
    document_routes = set()
    for row in rows:
        inputs.fields(row, ("url_sha256", "status", "resource_type", "service_identity",
                            "route_sha256", "body_sha256", "receipt_sha256", "route", "member"))
        if (not all(digest(row[k]) for k in ("url_sha256", "route_sha256", "body_sha256", "receipt_sha256"))
                or not isinstance(row["resource_type"], str) or row["resource_type"] not in MATERIAL
                or type(row["status"]) is not int or not 200 <= row["status"] < 300):
            raise ValueError("Unavailable observed response or provenance.")
        route = match(definition["routes"], row["route_sha256"], row["resource_type"])
        member = definition["routes"][route]["member"]
        if (route != row["route"] or member != row["member"] or adapters._identity_observation(
                row["service_identity"], definition["members"][member])["reason"] != "VERIFIED"):
            raise ValueError("An observed response disagrees with its reviewed component.")
        seen.add(route)
        if row["resource_type"] == "document" and row["url_sha256"] == document_hash:
            document_routes.add(route)
    if (not set(definition["required_routes"][case_id]) <= seen
            or not document_routes.intersection(definition["required_routes"][case_id])):
        raise ValueError("Missing required component responses for this case.")
    expected = definition.get("required_requests", {}).get(case_id, {})
    # Legacy external providers have no transaction measurements. Such a
    # provider cannot satisfy a newly registered per-state request contract.
    if expected and (request_fingerprints is None or any(
            set(values) != request_fingerprints.get(route) for route, values in expected.items())):
        raise RequestMismatch("Observed HTTP requests differ from the independently frozen state requirements.")
    return rows
