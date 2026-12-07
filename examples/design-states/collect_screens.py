"""Trusted local collector for self-contained HTML screens. Requires Gargli[design]."""
import hashlib
import json
import os
import sys
from pathlib import Path

from playwright.sync_api import Error, sync_playwright

from gargli.design_states import capture_screen, record_state


def capture_side(browser, request, parent, case, side, capture):
    # Both documents use the same isolated URL. Only the frozen entry is served.
    url = "https://gargli.invalid/screen.html"
    source = Path(request["source_root"]) / case[side]
    html = source.read_bytes()
    context = browser.new_context(viewport=case["viewport"], device_scale_factor=1,
                                  reduced_motion="reduce", color_scheme="light",
                                  timezone_id="UTC", service_workers="block")
    blocked = []

    def serve(route):
        if route.request.url == url and route.request.method == "GET" and route.request.is_navigation_request():
            route.fulfill(body=html, content_type="text/html; charset=utf-8",
                          headers={"Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; "
                                                               "style-src 'unsafe-inline'; img-src data:; form-action 'none'"})
        else:
            blocked.append(route.request.resource_type)
            route.abort()

    try:
        context.route("**/*", serve)
        page = context.new_page()
        page.on("pageerror", lambda error: blocked.append("pageerror"))
        document = page.goto(url)
        if document is None or document.status != 200:
            raise ValueError("The reviewed document was not loaded.")
        fingerprint = hashlib.sha256(document.body()).hexdigest()
        measurement = capture(request, parent, case["id"], side, page, input_sha256=fingerprint)
        if blocked or page.url != url:
            raise ValueError("This example requires a self-contained document.")
        return measurement
    finally:
        context.close()


def collect(request, *, capturers=None):
    capturers = {"screen": capture_screen} if capturers is None else capturers
    cases = {case["id"]: case for case in request["cases"]}
    rows = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for requirement in request["requirements"]:
            parent = requirement["id"]
            states = []
            for state in requirement["states"]:
                case = cases[state["case"]]
                kind = state["kind"]
                if kind not in capturers:
                    continue
                def measure(side):
                    return capture_side(browser, request, parent, case, side, capturers[kind])
                try:
                    reference = measure("reference")
                    current = measure("target")
                    repeats = {}
                    if kind == "screen" and reference["payload"] != current["payload"]:
                        # Marginal pixel differences require independent renders in new contexts.
                        repeats = {"repeat_reference": measure("reference"), "repeat_current": measure("target")}
                    proof = record_state(request, parent, case["id"], reference=reference, current=current, **repeats)
                except (Error, OSError, ValueError):
                    print(f"Unobserved state {parent}/{case['id']}", file=sys.stderr)
                    continue
                states.append(proof)
            rows.append({"id": parent, "status": "OBSERVED", "states": states})
        browser.close()
    return {"cases": rows}


if __name__ == "__main__":
    request_path = Path(os.environ["GARGLI_DESIGN_STATE_REQUEST"])
    print(json.dumps(collect(json.loads(request_path.read_bytes()))))
