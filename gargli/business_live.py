"""Collect a business verdict and its material responses from one real Chromium page."""
from contextlib import ExitStack
from hashlib import sha256
from urllib.parse import urldefrag

from . import design_components, design_live, design_state_service, inputs


def capture(request, case_id, page, *, open_state, observe, verify_response):
    """Return a private-packet reference suitable for the trusted checker's cases[].

    open_state(page, case_id) visits the frozen synthetic business state. It can return
    its response or responses. observe(page) reads the live business result and returns
    {status, observed}. verify_response(response, challenge) authenticates a receipt
    for this transaction and challenge, returning service_identity, body_sha256,
    receipt_sha256 and challenge. The verifier, not the application or model, supplies
    this binding. No headers, cookies or response bodies are included in the output.
    """
    from . import business_evidence

    challenge = request["cases"].get(case_id)
    if (request.get("schema") != "gargli-business-v1" or not design_components.digest(challenge)
            or case_id not in request["required_routes"]):
        raise ValueError("The business case does not belong to this checker invocation.")

    routes = {key:request["routes"][key] for key in request["required_routes"][case_id]}
    frozen = request.get("required_requests",{}).get(case_id)

    def authenticate(response, _route):
        receipt = verify_response(response, challenge)
        inputs.fields(receipt, ("challenge", "service_identity", "body_sha256", "receipt_sha256"))
        if receipt["challenge"] != challenge:
            raise ValueError("The transaction did not authenticate this business challenge.")
        return ({key:receipt[key] for key in ("service_identity","body_sha256","receipt_sha256")}, {})

    values, rows, url, _used = _transactions(
        page, routes, frozen, challenge, lambda: open_state(page,case_id), lambda: observe(page), authenticate)
    inputs.fields(values, ("status","observed"))
    return business_evidence.record(request, case_id, status=values["status"], observed=values["observed"],
                    responses=rows, document_url_sha256=sha256(urldefrag(url).url.encode()).hexdigest())


def _transactions(page, routes, fingerprints, challenge, perform, observe, authenticate, *,
                  previous=None, workflow=False, byte_budget=64*1024**2):
    """Capture exactly one measured HTTP batch, optionally in an already verified document."""
    context = page.context
    browser = context.browser
    if (not browser or browser.browser_type.name != "chromium" or context.pages != [page]
            or len(page.frames)!=1 or context.service_workers):
        raise ValueError("Use one isolated Chromium business page.")
    if previous is None:
        if page.url != "about:blank":
            raise ValueError("The business observation must start on a fresh document.")
    elif (page.url != previous[0] or
          not previous[1].evaluate("(root) => root === document.documentElement")):
        raise ValueError("The workflow document was replaced between steps.")
    if not isinstance(fingerprints,dict) or fingerprints.keys() != routes.keys():
        raise ValueError("A business step requires exact pre-dispatch request coverage.")
    available = {(key,fp) for key,values in fingerprints.items() for fp in values}
    authorized = set()
    health = design_live._PageHealth()
    started, received = [], []

    def track_start(req):
        health.request_started(req)
        if req.resource_type in design_components.MATERIAL:
            if len(started) < 64:
                started.append(req)
            else:
                health.issue = "The business observation exceeded its network budget."

    def track_response(response):
        if response.request.resource_type in design_components.MATERIAL:
            if len(received) < 64:
                received.append(response)
            else:
                health.issue = "The business observation exceeded its network budget."

    def unexpected(_):
        health.issue = "Another frame, worker, socket or page split the observed state."

    def direct_network(route):
        req = route.request
        try:
            key = design_components.match(routes, design_components.route_digest(req.url), req.resource_type)
            declared = req.headers.get("content-length")
            if ((workflow and previous is None and req.method not in ("GET","HEAD"))
                    or (previous is not None and req.resource_type=="document")
                    or req.redirected_from or req.frame != page.main_frame or health.issue or health.page_error
                    or (declared is not None and (not declared.isascii() or not declared.isdigit()
                                                  or len(declared)>7 or int(declared)>1024**2))):
                raise ValueError("Unexpected request source or length.")
            fingerprint = design_state_service.request_fingerprint(req.method,req.url,req.post_data_buffer or b"")
            if (key,fingerprint) not in available:
                raise ValueError("Unexpected or repeated transaction.")
            available.remove((key,fingerprint))
            authorized.add(req)
        except Exception:
            health.issue = "A business request was outside the authorized case transactions."
            route.abort("blockedbyclient")
            return
        # Terminal continuation prevents a lower-priority handler from rewriting a
        # checked method, URL or payload, or fulfilling it with a synthetic response.
        route.continue_()

    def healthy():
        return (not health.issue and not health.page_error and context.pages == [page]
                and len(page.frames) == 1 and not context.service_workers)

    try:
        with ExitStack() as cleanup:
            context.route("**/*", direct_network)
            cleanup.callback(context.unroute, "**/*", direct_network)
            page.route("**/*", direct_network)
            cleanup.callback(page.unroute, "**/*", direct_network)
            listeners = [(context, "request", track_start), (context, "response", track_response),
                         (context, "requestfailed", health.request_failed), (context, "page", unexpected),
                         (context, "serviceworker", unexpected), (page, "worker", unexpected),
                         (page, "frameattached", unexpected), (page, "websocket", health.socket_opened),
                         (page, "pageerror", health.failed)]
            for emitter, event, listener in listeners:
                emitter.on(event, listener)
                cleanup.callback(emitter.remove_listener, event, listener)

            selected = perform()
            chosen = [] if selected is None else (list(selected) if isinstance(selected, (list, tuple)) else [selected])
            current_url = page.url
            design_live._http_origin(current_url)
            # Ordered workflows read values only after their actual transactions and
            # authenticated session proofs have completed. Retain v1 callback order.
            verdict = None if workflow else observe()
            navigation = page.evaluate("() => performance.getEntriesByType('navigation')[0]?.name")
            documents = [r for r in received if r.request.resource_type == "document"]
            if (not healthy() or page.url != current_url or len(documents) != (1 if previous is None else 0) or
                    (documents and urldefrag(documents[0].url).url != urldefrag(current_url).url) or
                    not navigation or urldefrag(navigation).url != urldefrag(current_url).url or
                    len(started) != len(received) or set(started) != {r.request for r in received} or
                    len(chosen) > 64 or not set(chosen) <= set(received)):
                raise ValueError("The measured business state has incomplete network attribution.")
            if workflow and (available or set(started)!=authorized):
                raise ValueError("The workflow action did not finish its frozen HTTP batch.")
            remaining = byte_budget
            rows = []
            receipted = set()
            for response in tuple(received):
                peer = response.server_addr()
                if (response.frame != page.main_frame or not peer or not peer.get("ipAddress")
                        or response.from_service_worker or response.request.redirected_from
                        or not 200 <= response.status < 300):
                    raise ValueError("A business response lacks a direct successful network transaction.")
                design_live._http_origin(response.url)
                route_id = design_components.match(routes, design_components.route_digest(response.url),
                                                   response.request.resource_type)
                fields, authority = authenticate(response, route_id)
                row, length = design_state_service._transaction(response, routes, lambda _: fields, remaining)
                row.update(authority)
                if row["receipt_sha256"] in receipted:
                    raise ValueError("A business transaction receipt was reused.")
                receipted.add(row["receipt_sha256"])
                rows.append({**row, "challenge": challenge})
                remaining -= length
            if workflow:
                verdict = observe()
            if (not healthy() or page.url != current_url or len(rows) != len(received) or
                    len(started) != len(received)):
                raise ValueError("The business state changed during transaction verification.")
            if previous is not None and not previous[1].evaluate("(root) => root === document.documentElement"):
                raise ValueError("The observed workflow document changed during the step.")
            return verdict,rows,current_url,byte_budget-remaining
    except Exception:
        # Provider errors can include raw URLs, query parameters and credentials.
        raise ValueError("The live business result could not be attributed to its reviewed transactions.") from None
