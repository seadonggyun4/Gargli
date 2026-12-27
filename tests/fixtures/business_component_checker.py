"""Operator-owned test checker for three independently signed loopback services."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit
from urllib.request import urlopen


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def main():
    package, origin_file = sys.argv[1:]
    sys.path.insert(0, package)
    from gargli.business_live import capture
    from playwright.sync_api import sync_playwright
    origins = json.loads(Path(origin_file).read_text())
    if os.environ["GARGLI_SERVICE_PHASE"] == "identity":
        members = {}
        for key, origin in origins.items():
            with urlopen(origin + "/identity", timeout=3) as reply:
                identity = json.load(reply)
                if identity is not None:
                    members[key] = identity
        print(json.dumps({"component_identities": members}))
        return

    req = json.loads(Path(os.environ["GARGLI_BUSINESS_REQUEST"]).read_bytes())

    def verify_response(response, challenge):
        url = urlsplit(response.url)
        source, = [key for key, origin in origins.items() if origin == url.scheme + "://" + url.netloc]
        signed = response.header_value("X-Fixture-Receipt")
        signature = response.header_value("X-Fixture-Signature")
        if not signed or not signature or not hmac.compare_digest(
                hmac.digest(("synthetic-" + source).encode(), signed.encode(), "sha256").hex(), signature):
            raise ValueError("Missing authentic fixture receipt")
        fields = json.loads(signed)
        if (fields["url"] != response.url or fields["method"] != response.request.method or
                fields["status"] != response.status or fields["challenge"] != challenge or
                fields["request_body_sha256"] != sha(response.request.post_data_buffer or b"") or
                fields["body_sha256"] != sha(response.body())):
            raise ValueError("Receipt did not authenticate this exact transaction")
        return {"challenge": fields["challenge"], "service_identity": fields["identity"],
                "body_sha256": fields["body_sha256"], "receipt_sha256": sha(signed.encode())}

    rows = []
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        for case, challenge in req["cases"].items():
            context = browser.new_context(service_workers="block")
            try:
                # All three loopback issuers stamp the challenge when serving the actual request.
                context.set_extra_http_headers({"X-Fixture-Challenge": challenge})
                def open_state(page, case_id):
                    document = page.goto(origins["cms"] + "/" + case_id)
                    page.locator("body[data-ready]").wait_for()
                    return document

                def observe(page):
                    valid = page.locator("#action").is_enabled()
                    if case == "roster":
                        valid = valid and page.locator("#count").inner_text() == "1"
                    return {"status":"PASS" if valid else "FAIL",
                            "observed":"EXPECTED_ROSTER_OR_MENU" if valid else "UNEXPECTED_ROSTER_OR_MENU"}

                rows.append(capture(req, case, context.new_page(), open_state=open_state,
                                    observe=observe, verify_response=verify_response))
            except ValueError:
                rows.append({"id": case, "status":"UNVERIFIED", "observed":"COLLECTION_UNAVAILABLE"})
            finally:
                context.close()
        browser.close()
    print(json.dumps({"cases":rows}))


if __name__ == "__main__":
    main()
