"""Trusted checker for the disposable clerk/reviewer workflow in the stdio tests."""
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit
from urllib.request import urlopen


def digest(data):
    return sha256(data).hexdigest()


def main():
    package, fixture_file = sys.argv[1:]
    sys.path.insert(0, package)

    fixture = json.loads(Path(fixture_file).read_bytes())
    origins = fixture["origins"]
    if os.environ["GARGLI_SERVICE_PHASE"] == "identity":
        identities = {}
        for member, origin in origins.items():
            with urlopen(origin + "/identity", timeout=3) as reply:
                identities[member] = json.load(reply)
        print(json.dumps({"component_identities": identities}))
        return

    from gargli import business_workflow
    from playwright.sync_api import sync_playwright

    request = json.loads(Path(os.environ["GARGLI_BUSINESS_REQUEST"]).read_bytes())

    def verify(response, challenge):
        parts = urlsplit(response.url)
        member, = [name for name, origin in origins.items() if origin == parts.scheme + "://" + parts.netloc]
        signed = response.header_value("X-Test-Receipt")
        signature = response.header_value("X-Test-Signature")
        if not signed or not signature:
            raise ValueError("Missing synthetic issuer receipt")
        exact = hmac.digest(fixture["keys"][member].encode(), signed.encode(), "sha256").hex()
        if not hmac.compare_digest(exact, signature):
            raise ValueError("Unauthenticated synthetic response")
        proof = json.loads(signed)
        if (proof["challenge"] != challenge or proof["url"] != response.url
                or proof["method"] != response.request.method or proof["status"] != response.status
                or proof["request_body"] != digest(response.request.post_data_buffer or b"")
                or proof["body"] != digest(response.body())):
            raise ValueError("The issuer receipt belongs to another transaction")
        verified = {"challenge": challenge, "service_identity": proof["identity"],
                    "body_sha256": proof["body"], "receipt_sha256": digest(signed.encode())}
        if member == "records":
            verified.update(actor_sha256=proof["actor"], session_sha256=proof["session"])
        return verified

    rows = []
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        try:
            for case in request["cases"]:
                def context(session):
                    ctx = browser.new_context(service_workers="block")
                    # The synthetic issuer, independently of the checked page, owns
                    # the mapping from this session to its role and jurisdiction.
                    ctx.add_cookies([{"name": "fixture_session", "value": fixture["accounts"][session],
                                      "url": origins["cms"]}])
                    return ctx

                def perform(page, step, challenge):
                    page.context.set_extra_http_headers({"X-Test-Challenge": challenge})
                    if step in ("initial", "second-session"):
                        page.goto(origins["cms"] + "/view")
                    page.get_by_role("button", name="Filtered" if step == "filter" else "All", exact=True).click()
                    page.locator("output[data-ready=yes]").wait_for()

                def observe(page, step):
                    return {"roster": json.loads(page.locator("output").inner_text())}

                try:
                    rows.append(business_workflow.capture(request, case, new_context=context, perform=perform,
                                                          observe=observe, verify_response=verify))
                except ValueError:
                    rows.append({"id": case, "status": "UNVERIFIED", "observed": "Unattributed workflow"})
        finally:
            browser.close()
    print(json.dumps({"cases": rows}))


if __name__ == "__main__":
    main()
