"""Response-bound Chromium evidence for required states on a reviewed deployment.

The operator's verifier authenticates each actual request using its own service
receipt (for example a request-correlated proxy or container observation).
Gargli captures the response bytes and rendered state, validates them against
independent deployment probes, and retains bounded digest-only provenance.
"""
import base64
from hashlib import sha256
import secrets
from urllib.parse import urldefrag

from . import control_delivery, design_components, design_external, design_live, design_states, inputs


def _hash(value):
    return sha256(value.encode()).hexdigest()


_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")


def request_fingerprint(method, url, body=b""):
    """Hash exact HTTP semantics from an independent operator fixture."""
    if method not in _METHODS or not isinstance(body, bytes) or len(body) > 1024**2:
        raise ValueError("Expected a bounded reviewed HTTP transaction.")
    design_components.route_digest(url)
    return inputs.digest([method, _hash(url), sha256(body).hexdigest()])


def _transaction(response, routes, verify_response, remaining):
    request = response.request
    method = request.method
    if method not in _METHODS:
        raise ValueError("Unrecognized HTTP request method.")
    base = {"url_sha256": _hash(response.url), "resource_type": request.resource_type,
            "status": response.status}
    row, length = design_live._component_witness(response, routes, verify_response, base, remaining)
    if method not in ("GET", "HEAD"):
        declared = request.header_value("content-length")
        if declared and (len(declared) > 7 or not declared.isascii() or
                         not declared.isdigit() or int(declared) > 1024**2):
            raise ValueError("Request body exceeds the observation budget.")
    body = request.post_data_buffer or b""
    if len(body) > 1024**2:
        raise ValueError("Request body exceeds the observation budget.")
    request_body = sha256(body).hexdigest()
    row.update(method=method, request_body_sha256=request_body,
               request_sha256=inputs.digest([method, base["url_sha256"], request_body]))
    return row, length


def _page_origin(page):
    return design_live._http_origin(page.url)


def _deployed_payload(request, parent, child, page, state, observe, pdf_options, reset_state=None, **control_options):
    if state["kind"] == "keyboard":
        if not callable(observe):
            raise ValueError("A keyboard state requires an observed outcome.")
        return design_states._keyboard_payload(request, parent, child, "target", page, observe,
                                               _page_origin)
    if state["kind"] == "screen":
        return design_states._screen_payload(request,parent,child,"target",page,origin_of=_page_origin,
                                             reset_state=reset_state, **control_options)
    design_states._measure(request, parent, child, "target", page, origin_of=_page_origin)
    options = {"format": "A4", "prefer_css_page_size": True, "print_background": True}
    if pdf_options and any(key not in options or val != options[key] for key,val in pdf_options.items()):
        raise ValueError("A submitted A4 observation must capture the entire actual print document.")
    raw = page.pdf(**options)
    if not 0 < len(raw) <= design_states.PDF_LIMIT or not raw.startswith(b"%PDF-"):
        raise ValueError("The actual deployment did not yield a bounded PDF.")
    return {"pdf": base64.b64encode(raw).decode("ascii")}


def _document_routes(scope, child):
    return [name for name in scope["required_routes"][child]
            if scope["routes"][name]["resource_types"] == ["document"]]


def _reviewed_documents(scope, child, pages, responses):
    """Freeze which actual document owns each role before any reviewed keyboard input."""
    plan = scope.get("navigation", {}).get(child)
    routes = plan["source_documents"] if plan else _document_routes(scope, child)
    if len(routes) != len(pages) or len(routes) not in (1, 2):
        raise ValueError("The reviewed screen requires its registered document or opener/preview pair.")
    observed = {}
    for owner, expected in zip(pages, routes, strict=True):
        documents = [r for r in responses if r.request.resource_type == "document" and r.frame == owner.main_frame]
        if (len(documents) != 1 or len(owner.frames) != 1 or
                urldefrag(documents[0].url).url != urldefrag(owner.url).url or
                design_components.match(scope["routes"], design_components.route_digest(documents[0].url),
                                        "document") != expected):
            raise ValueError("The reviewed opener or measured document does not match its own registered route.")
        observed[owner] = documents[0]
    return observed


def capture_target(request, parent_id, case_id, page, *, open_state, verify_response,
                   observe=None, pdf_options=None, reset_state=None, print_backend=None, workflow_backend=None):
    """Observe one target state in a fresh authenticated Chromium page.

    open_state(page, case) establishes the registered state and may return the
    response(s) proving it. verify_response(response) independently verifies
    per-request provenance and returns service_identity, body_sha256 and a
    transaction-specific receipt_sha256. Browser pixels and all required
    material responses belong to this fresh navigation, including resources
    fetched by actions, keyboard inputs and print rendering.
    """
    from playwright.sync_api import Error, Page

    state, case = design_states._selection(request, parent_id, case_id)
    scope = request.get("service_routes")
    browser = page.context.browser
    if (not scope or not browser or browser.browser_type.name != "chromium" or page.url != "about:blank"
            or page.viewport_size != case["viewport"] or len(page.frames) != 1 or page.context.pages != [page]):
        raise ValueError("Expected a fresh Chromium page and reviewed deployment routes.")
    health = design_live._PageHealth()
    responses, started = [], []

    def on_request(req):
        health.request_started(req)
        if len(started) >= 1024:
            health.issue = "Request budget exceeded."
        else:
            started.append(req)

    def on_response(response):
        if len(responses) >= 1024:
            health.issue = "Response budget exceeded."
        else:
            responses.append(response)

    context = page.context
    opener = page
    pages = [opener]
    def nested_frame(frame):
        if frame.parent_frame is not None:
            health.issue = "A nested document needs its own deployment attribution."

    # Playwright disables Chromium's HTTP cache while routing is active. Fall
    # through without altering any request. A state needs a real transaction
    # for each receipt, including network navigations created by a print popup.
    def network_only(route):
        route.fallback()

    context.route("**/*", network_only)
    local_events = {"pageerror": health.failed, "websocket": health.socket_opened, "frameattached": nested_frame}

    def watch_page(new):
        if len(pages) > 1:
            health.issue = "Unexpected additional browsing context."
        pages.append(new)
        for event, handler in local_events.items():
            new.on(event, handler)

    for event, handler in local_events.items():
        opener.on(event, handler)
    handlers = {"response": on_response, "request": on_request, "requestfailed": health.request_failed,
                "page": watch_page}
    for event, handler in handlers.items():
        context.on(event, handler)
    reviewed = state["kind"] == "screen" and bool(case.get("control_contracts") or case.get("form_contract"))
    nav_plan = scope.get("navigation", {}).get(case_id)
    navigation = None
    original_docs = {}
    watched_documents = []
    def document_changed(frame):
        if navigation is None or not navigation.accepts(frame):
            health.issue = "A reviewed document navigated outside its registered control action."

    transactions = {}
    remaining = 64 * 1024**2

    def authenticate(response):
        nonlocal remaining
        if response not in transactions:
            address = response.server_addr()
            if (not address or not address.get("ipAddress") or response.from_service_worker
                    or response.request.redirected_from or not 200 <= response.status < 300):
                raise ValueError("A material response lacks direct successful network provenance.")
            design_live._http_origin(response.url)
            row, size = _transaction(response, scope["routes"], verify_response, remaining)
            remaining -= size
            transactions[response] = row
        return transactions[response]

    def begin_navigation(active):
        # Chromium can discard a document's response bytes after navigation.
        # Authenticate all of its material transactions before activating the link.
        material = [r for r in started if r.resource_type in design_components.MATERIAL]
        if len(material) > 64:
            raise ValueError("Starting document exceeded its transaction budget.")
        for req in material:
            response = req.response()
            if response is None or response not in responses:
                raise ValueError("Starting document has an unresolved material response.")
            authenticate(response)
        navigation.begin(active)

    try:
        selected = open_state(opener, case)
        if isinstance(selected, Page):
            if ((state["kind"] != "a4" and not reviewed) or len(pages) != 2 or pages[-1] != selected
                    or selected.opener() != opener):
                raise ValueError("Expected the actual print popup from the observed opener.")
            page, selected = selected, []
        else:
            selected = [] if selected is None else (list(selected) if isinstance(selected,(list,tuple)) else [selected])
            if len(pages) != 1:
                raise ValueError("Unselected popup while capturing the registered state.")
        if reviewed:
            original_docs = _reviewed_documents(scope,case_id,pages,responses)
            if nav_plan:
                navigation = control_delivery.NavigationWindow(page, started)
            for owner in pages:
                owner.on("framenavigated",document_changed)
                watched_documents.append(owner)
        origin = design_live._http_origin(page.url)
        if not set(selected) <= set(responses) or len(selected) > 64:
            raise ValueError("The adapter must identify responses from the measured page.")
        options = {}
        if navigation is not None:
            options.update(navigation_started=begin_navigation, navigation_finished=navigation.finish)
        if workflow_backend is not None:
            options["workflow_backend"] = workflow_backend
        if print_backend is not None:
            options["print_backend"] = print_backend
        payload = _deployed_payload(request, parent_id, case_id, page, state, observe, pdf_options, reset_state, **options)
        if (health.issue or health.page_error or design_live._http_origin(page.url) != origin
                or context.pages != pages):
            raise ValueError("Deployment state did not remain on a healthy document.")
        # In a real print popup also attribute the initiating business page.
        # BrowserContext listeners were installed before either navigation.
        matches = []
        documents = {}
        rendered_url = page.url
        for owner in pages:
            current = [r for r in responses if r.request.resource_type == "document" and r.frame == owner.main_frame]
            document_url = owner.evaluate("() => performance.getEntriesByType('navigation')[0]?.name")
            if (len(owner.frames) != 1 or not document_url or not current or
                    urldefrag(document_url).url != urldefrag(current[-1].url).url or
                    design_live._http_origin(current[-1].url) != design_live._http_origin(owner.url)):
                raise ValueError("Missing current navigation for deployed state.")
            # Keep both the starting screen's real transactions and the ones
            # triggered by its navigation. They serve different claims.
            document = original_docs[owner] if navigation is not None else current[-1]
            documents[owner] = document
            # Responses from a prior document cannot establish this state's
            # provenance. Include unresolved material requests in the check.
            start = started.index(document.request)
            pending = [req for req in started[start:]
                       if req.frame == owner.main_frame and req.resource_type in design_components.MATERIAL]
            received = [r for r in responses if r.request in pending]
            if set(pending) != {r.request for r in received}:
                raise ValueError("Incomplete material responses for the measured state.")
            matches.extend(received)
        if not 1 <= len(matches) <= 64 or not set(selected) <= set(matches):
            raise ValueError("Incomplete material responses for the measured state.")
        counts = len(started), len(responses)
        witnesses = [authenticate(response) for response in matches]
        if (health.issue or health.page_error or (len(started), len(responses)) != counts
                or context.pages != pages or page.url != rendered_url):
            raise ValueError("Deployment state or request inventory changed during verification.")
        document = documents[page]
        bound = design_states._binding(request, parent_id, case_id)
        if reviewed and navigation is None:
            _reviewed_documents(scope,case_id,pages,responses)
        observation = {"binding_sha256": inputs.digest(bound), "payload_sha256": inputs.digest(payload),
                       "capture_id": secrets.token_hex(32), "document_url_sha256": _hash(document.url),
                       "target_url_sha256": _hash(page.url), "responses": witnesses}
        if reviewed and len(pages) == 2:
            # Responses use transaction-specific verifier receipts, including for
            # identical page bodies served by the same CMS. Persist no raw URL.
            observation["reviewed_popup"] = {
                role: witnesses[matches.index(documents[owner])]["receipt_sha256"]
                for role,owner in zip(("opener","preview"),pages,strict=True)}
        if navigation is not None:
            observation["reviewed_navigation"] = navigation.evidence(nav_plan, matches, witnesses, original_docs, pages)
        return {"binding": bound, "side": "target", "input_sha256": request["snapshot"],
                "payload": payload, "deployment": observation}
    except Error:
        raise ValueError("Chromium could not observe an independently attributed deployment state.") from None
    finally:
        for owner in watched_documents:
            owner.remove_listener("framenavigated",document_changed)
        context.unroute("**/*", network_only)
        for event, handler in handlers.items():
            context.remove_listener(event, handler)
        for owner in pages:
            for event, handler in local_events.items():
                owner.remove_listener(event, handler)


def verify(envelope, binding, audit):
    """Re-score one state independently of its siblings and other components."""
    error = design_states._ProofError
    proof = envelope["deployment"]
    inputs.fields(proof, ("binding_sha256", "payload_sha256", "capture_id", "document_url_sha256",
                         "target_url_sha256", "responses"), ("reviewed_popup", "reviewed_navigation"))
    context = envelope["binding"]
    if (inputs.digest(context) != proof["binding_sha256"] or
            inputs.digest(envelope["payload"]) != proof["payload_sha256"] or
            not all(design_external._digest(proof[k]) for k in ("capture_id", "target_url_sha256", "document_url_sha256"))):
        raise error("STATE_DEPLOYMENT_BINDING_MISMATCH")
    definition = binding["component_set"]
    expected = design_components.expected(binding,context["snapshot"])
    if (not isinstance(audit,dict) or audit.get("expected") != expected or
            definition["target_snapshot"] != context["snapshot"]):
        raise error("STATE_SERVICE_NOT_VERIFIED")
    rows = proof["responses"]
    if not isinstance(rows,list) or not 1 <= len(rows) <= 64:
        raise error("STATE_RESPONSE_MISSING")
    witness_rows, keys, fingerprints = [], set(), {}
    for row in rows:
        if not isinstance(row,dict):
            raise error("STATE_RESPONSE_INVALID")
        method = row.get("method")
        body = row.get("request_body_sha256")
        if (method not in _METHODS or
                not design_external._digest(body) or row.get("request_sha256") != inputs.digest([method,row.get("url_sha256"),body])):
            raise error("STATE_REQUEST_BINDING_MISMATCH")
        witness = {k:v for k,v in row.items() if k not in ("method","request_body_sha256","request_sha256")}
        receipt = witness.get("receipt_sha256")
        if not design_external._digest(receipt) or receipt in keys or receipt in (
                witness.get("body_sha256"),row["request_sha256"],row.get("url_sha256"),row.get("route_sha256")):
            raise error("STATE_RESPONSE_REPLAY")
        witness_rows.append(witness)
        keys.add(receipt)
        name = row.get("route")
        if not isinstance(name, str):
            raise error("STATE_RESPONSE_INVALID")
        fingerprints.setdefault(name, set()).add(row["request_sha256"])
    try:
        design_components.witnesses(definition, context["case_id"], witness_rows, proof["document_url_sha256"],
                                    request_fingerprints=fingerprints)
    except design_components.RequestMismatch:
        raise error("STATE_REQUEST_BINDING_MISMATCH") from None
    except (ValueError, KeyError, TypeError):
        raise error("STATE_COMPONENT_UNVERIFIED") from None
    reviewed = context["kind"] == "screen" and ("reviewed_controls" in envelope["payload"] or "form" in envelope["payload"])
    nav_plan = definition.get("navigation", {}).get(context["case_id"])
    if bool(nav_plan) != ("reviewed_navigation" in proof) or (nav_plan and not reviewed):
        raise error("STATE_REVIEWED_NAVIGATION_UNVERIFIED")
    nav_summary = None
    if nav_plan:
        try:
            nav_summary = control_delivery.verify(nav_plan, proof, envelope["payload"], rows)
        except (KeyError, TypeError, ValueError):
            raise error("STATE_REVIEWED_NAVIGATION_UNVERIFIED") from None
    routes = (nav_plan["source_documents"] if nav_plan else _document_routes(definition,context["case_id"])) if reviewed else []
    popup = proof.get("reviewed_popup")
    if (reviewed and len(routes) not in (1, 2)) or (len(routes) == 2) != ("reviewed_popup" in proof):
        raise error("STATE_REVIEWED_DOCUMENT_UNVERIFIED")
    if len(routes) == 2:
        inputs.fields(popup,("opener","preview"))
        documents = [row for row in witness_rows if row["resource_type"] == "document"]
        if nav_summary:
            if [popup["opener"], popup["preview"]] != nav_summary["source_documents"]:
                raise error("STATE_REVIEWED_DOCUMENT_UNVERIFIED")
            documents = [r for r in documents if r["receipt_sha256"] in nav_summary["source_documents"]]
        if (len(documents) != 2 or
                any(sum(row["route"] == route and row["receipt_sha256"] == popup[role] for row in documents) != 1
                    for role,route in zip(("opener","preview"),routes,strict=True)) or
                not any(row["receipt_sha256"] == popup["preview"] and row["url_sha256"] == proof["document_url_sha256"]
                        for row in documents)):
            raise error("STATE_REVIEWED_DOCUMENT_UNVERIFIED")
    elif reviewed:
        documents = [row for row in witness_rows if row["resource_type"] == "document"]
        if nav_summary:
            documents = [r for r in documents if r["receipt_sha256"] in nav_summary["source_documents"]]
        if len(documents) != 1 or documents[0]["route"] != routes[0]:
            raise error("STATE_REVIEWED_DOCUMENT_UNVERIFIED")
    if reviewed:
        start_receipt = popup["preview"] if popup else documents[0]["receipt_sha256"]
        source = next(row for row in documents if row["receipt_sha256"] == start_receipt)
        try:
            control_delivery.verify_prints(envelope["payload"], source)
        except (KeyError, TypeError, ValueError):
            raise error("STATE_PRINT_JOB_DOCUMENT_UNVERIFIED") from None
    if reviewed:
        try:
            control_delivery.verify_workflow_responses(envelope["payload"], rows)
        except (ValueError, KeyError, TypeError) as exc:
            raise error("STATE_WORKFLOW_RESPONSE_UNVERIFIED") from exc
    members = sorted({row["member"] for row in witness_rows})
    for name in members:
        member = expected["members"][name]
        for phase in ("before","after"):
            probe = audit.get(phase)
            observed = probe.get("members", {}).get(name) if isinstance(probe,dict) else None
            if not isinstance(observed,dict) or observed.get("reason") != "VERIFIED" or observed.get("identity") != member:
                raise error("STATE_COMPONENT_BEFORE_UNVERIFIED" if phase == "before" else "STATE_COMPONENT_AFTER_UNVERIFIED")
    summary = [{k:row[k] for k in ("route","member","resource_type","status","method","request_sha256",
                                   "body_sha256","receipt_sha256")} for row in rows]
    return {"capture_sha256": inputs.digest(proof), "document_url_sha256": proof["document_url_sha256"],
            **({"reviewed_popup":popup} if popup else {}),
            **({"reviewed_navigation":nav_summary} if nav_summary else {}),
            "members": members, "response_count": len(rows), "responses_sha256": inputs.digest(summary),
            "responses": summary[:16], "_transaction_keys": {"capture:"+proof["capture_id"],
                                                            *("receipt:"+key for key in keys)}}
