"""Chromium capture for an operator-reviewed deployment checker (never opens a target from model input)."""
from contextlib import ExitStack
import hashlib
from pathlib import Path
from urllib.parse import urldefrag, urlsplit, urlunsplit

from . import design_browser, design_external, design_toggles


_MATERIAL = frozenset({"document", "xhr", "fetch", "script", "stylesheet", "font", "image", "media"})


class _PageHealth:
    issue = None
    page_error = None

    def failed(self, _error):
        # Do not attach potentially sensitive exception text to the observation.
        self.page_error = "JavaScriptError"

    def request_failed(self, request):
        if request.resource_type in _MATERIAL:
            self.issue = "A required deployment request did not produce a response."

    def socket_opened(self, _socket):
        self.issue = "WebSocket messages lack per-response deployment attribution."

    def request_started(self, request):
        if request.resource_type == "eventsource":
            self.issue = "Event stream messages lack per-response deployment attribution."


def _http_origin(url):
    parts = urlsplit(url)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.hostname == "gargli.invalid"):
        raise ValueError("Expected a real HTTP(S) deployment document.")
    return urlunsplit((parts.scheme, parts.netloc, "", "", ""))



def _component_witness(response, routes, verify, base, remaining_bytes):
    from . import design_components, inputs

    key = design_components.route_digest(response.url)
    route = design_components.match(routes, key, base["resource_type"])
    length = response.headers.get("content-length", "")
    encoding = response.headers.get("content-encoding", "identity")
    if (not isinstance(encoding, str) or encoding.lower() != "identity" or not isinstance(length, str)
            or not length.isascii() or not length.isdigit() or len(length) > 9
            or int(length) > min(design_browser.MAX_ASSET, remaining_bytes)):
        raise ValueError("A bounded response body is required for its component receipt.")
    actual = verify(response)
    inputs.fields(actual, ("service_identity", "body_sha256", "receipt_sha256"))
    body = response.body()
    if (not isinstance(body, bytes) or len(body) != int(length)
            or hashlib.sha256(body).hexdigest() != actual["body_sha256"]
            or not design_components.digest(actual["receipt_sha256"])):
        raise ValueError("Component response bytes differ from their authenticated receipt.")
    return ({**base, **actual, "route": route, "member": routes[route]["member"], "route_sha256": key}, len(body))


def capture_case(request, case_id, page, *, open_case, identity_from_response,
                 route_aliases=None, probe_toggles=False):
    """Collect one case on a fresh page in a trusted, optionally authenticated Chromium context.

    open_case(page, case) navigates to the reviewed route/state and returns the actual
    response or sequence of responses identifying the application under test.
    identity_from_response(response) verifies provenance on each selected response.
    Both callbacks belong to the operator's checker. No cookies, URLs or response bodies
    are included in the public receipt.
    """
    from playwright.sync_api import Error

    case, = [c for c in request["cases"] if c["id"] == case_id]
    browser = page.context.browser
    if (not browser or browser.browser_type.name != "chromium" or page.url != "about:blank"
            or page.viewport_size != case["viewport"]):
        raise ValueError("Use a fresh Chromium page at the frozen case viewport.")
    health = _PageHealth()
    responses = []

    def received(response):
        if len(responses) >= 1024:
            health.issue = "Too many responses for a single deployment observation."
        else:
            responses.append(response)

    page.on("response", received)
    page.on("pageerror", health.failed)
    page.on("requestfailed", health.request_failed)
    page.on("websocket", health.socket_opened)
    page.on("request", health.request_started)
    try:
        with ExitStack() as contexts:
            exclusions = case.get("excluded_regions", [])
            pairs = [(c["reference"], c["target"]) for c in request["cases"]]
            reference = design_browser._observe(
                browser, Path(request["reference_root"]), case, "reference", request["baseline"],
                exclusions, route_pairs=pairs, retained_contexts=contexts, keep_png=True)
            selected = open_case(page, case)
            initial = page.url
            origin = _http_origin(initial)
            selected = selected if isinstance(selected, (list, tuple)) else [selected]
            if not 1 <= len(selected) <= 64:
                raise ValueError("Select the actual deployment response(s) for this case.")
            selected = list(dict.fromkeys(selected))
            aliases = dict(route_aliases or {})
            entry = urlsplit(initial)
            aliases.setdefault(urlunsplit((entry.scheme, entry.netloc, entry.path, "", "")), case["reference"])
            target = design_browser._measure_page(
                page, health, case, "target", exclusions, aliases, expected_content=reference.content_observed,
                keep_scene=probe_toggles, keep_png=True, origin_url=origin)
            promotions, issues = (), ()
            if probe_toggles and (len(target.controls) > len(reference.controls) or case.get("toggle_count")):
                promotions, issues = design_toggles.prove(reference.toggle_scene, target.toggle_scene,
                                                         target.controls, case.get("toggle_count"))
            elif case.get("toggle_count"):
                raise ValueError("The frozen case requires a reviewed live toggle probe.")
            measured = page.evaluate("""() => [innerWidth, innerHeight, devicePixelRatio,
                matchMedia('(prefers-color-scheme: light)').matches,
                matchMedia('(prefers-reduced-motion: reduce)').matches,
                Intl.DateTimeFormat().resolvedOptions().timeZone]""")
            if measured != [case["viewport"]["width"], case["viewport"]["height"], 1, True, True, "UTC"]:
                raise ValueError("The live viewport or rendering environment differs from the reference.")
            if health.issue or health.page_error or _http_origin(page.url) != origin:
                raise ValueError("The deployment capture did not remain on a healthy reviewed page.")
            # Identify the active document by its navigation response. Same-document SPA
            # paths can change without another document response. Reject replacement with
            # an unrelated document after the checker selected its capture responses.
            documents = [r for r in responses if r.request.resource_type == "document"
                         and not r.from_service_worker and r.frame == page.main_frame and 200 <= r.status < 300]
            navigation = page.evaluate("() => performance.getEntriesByType('navigation')[0]?.name")
            if (not documents or not navigation or urldefrag(documents[-1].url).url != urldefrag(navigation).url
                    or _http_origin(documents[-1].url) != origin):
                raise ValueError("Missing current network document for the measured page.")
            start = responses.index(documents[-1])
            if len(page.frames) != 1:
                raise ValueError("A nested document needs its own reviewed deployment capture.")
            # Include dependencies fetched while open_case was preparing the page:
            # framework hydration often finishes before it returns the document.
            for resource in responses[start:]:
                if (resource.request.resource_type in _MATERIAL and resource.frame == page.main_frame
                        and resource not in selected):
                    selected.append(resource)
            if len(selected) > 64:
                raise ValueError("Too many attributable responses for this observation.")
            witnesses = []
            remaining_response_bytes = 64 * 1024 * 1024
            for response in selected:
                if (response not in responses[start:] or response.from_service_worker
                        or response.frame != page.main_frame or not 200 <= response.status < 300):
                    raise ValueError("Selected evidence is not a successful response for this live document.")
                _http_origin(response.url)
                base = {"url_sha256": hashlib.sha256(response.url.encode()).hexdigest(),
                        "status": response.status, "resource_type": response.request.resource_type}
                if "component_routes" in request:
                    witness, size = _component_witness(response, request["component_routes"], identity_from_response,
                                                       base, remaining_response_bytes)
                    witnesses.append(witness)
                    remaining_response_bytes -= size
                else:
                    witnesses.append({**base, "service_identity": identity_from_response(response)})
            identity = None
            if "component_routes" not in request:
                identity = witnesses[0]["service_identity"]
                if not isinstance(identity, dict) or any(w["service_identity"] != identity for w in witnesses):
                    raise ValueError("Deployment identities differ between the selected responses.")
            return design_external.record(
                request, case_id, reference, target, service_identity=identity, response_evidence=witnesses,
                document_url_sha256=hashlib.sha256(documents[-1].url.encode()).hexdigest(),
                target_url_sha256=hashlib.sha256(page.url.encode()).hexdigest(),
                viewport=page.viewport_size, promotions=promotions, promotion_issues=issues)
    except Error:
        raise ValueError("Chromium could not observe the reviewed live scene.") from None
    finally:
        page.remove_listener("response", received)
        page.remove_listener("pageerror", health.failed)
        page.remove_listener("requestfailed", health.request_failed)
        page.remove_listener("websocket", health.socket_opened)
        page.remove_listener("request", health.request_started)
