"""Exercise one source-owned design requirement in two distinct QA environments."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import hashlib
import importlib.util
import json
import socket
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from gargli import inputs
from gargli.mcp_tools import ToolSession


DEPLOYMENT = "a" * 64
INSTANCE = "c" * 64
SCOPE = {"id": "one", "region": "content", "reference": "reference/design.html",
         "target": "product/page.html", "reference_selector": "body", "target_selector": "body",
         "viewport": {"width": 240, "height": 180}}
BRIEF = "Implement the page as designed."
HTML = ('<!doctype html><style>html,body{margin:0}body{height:100vh}button{margin:8px}</style>'
        '<main><button id="review">Review</button></main>')
CHECKLIST = {"request": "Implement the page", "include": ["application"], "exclude": [], "items": []}


class DesignProject:
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.path = self.root / "gargli.json"
        for name in ("reference", "product", "checks"):
            (self.root / name).mkdir()
        (self.root / SCOPE["reference"]).write_text(HTML)
        # This matching local build must never certify a remotely misrendered page.
        (self.root / SCOPE["target"]).write_text(HTML)
        (self.root / "request.txt").write_text(BRIEF)
        self.manifest = {"regions": [{"id": "content", "label": "Applicant record", "aliases": []}],
                         "cases": [dict(SCOPE)]}
        self.write_manifest()
        (self.root / "checks/check.py").write_text("raise AssertionError('unexpected checker invocation')")
        self.binding = {"service": "applicant", "environment": "dev", "deployment": DEPLOYMENT,
                        "deployment_kind": "docker-compose-image-config", "instance": INSTANCE,
                        "probe_timeout_seconds": 3}
        self.checker = {"target_mode": "external-service", "format": "cases-json", "version": "1",
                        "timeout_seconds": 45, "argv": [sys.executable, "-I", "-B", "checks/check.py"],
                        "service_binding": self.binding}
        self.design = {"request": "request.txt", "manifest": "manifest.json", "external_checker": "live"}
        self.config = {"root": ".", "environment": "dev", "task": "ui-dev", "project_scope": "ui",
                       "target": ["product"], "baseline": ["reference", "checks", "request.txt", "manifest.json"],
                       "checkers": {"live": self.checker}, "design": self.design}

    def write_manifest(self):
        (self.root / "manifest.json").write_text(json.dumps(self.manifest))

    def register(self, *, checklist=CHECKLIST):
        self.path.write_text(json.dumps(self.config))
        self.session = ToolSession(self.path)
        self.registered = self.session.call("gargli_register", {"checklist": checklist})
        return self.registered

    def submit(self, request_id="one-request"):
        return self.session.call("gargli_submit", {"contract": self.registered["contract"],
                                                  "snapshot": self.registered["snapshot"], "request_id": request_id})


class ExternalDesignRegistration(DesignProject, unittest.TestCase):
    def test_content_surface_is_frozen_under_the_same_case_in_both_environments(self):
        (self.root / "request.txt").write_text("Exclude the top bar.")
        self.manifest["regions"].append({"id":"topbar", "label":"Top bar", "aliases":[],
                                         "reference_selector":"header.top", "target_selector":"header.host"})
        self.manifest["cases"].append(dict(SCOPE, id="top", region="topbar",
                                           reference_selector="header.top", target_selector="header.host"))
        surface = {"reference_selector":"main", "target_selector":"#root .content",
                   "preserve_regions":["topbar"], "absent_regions":{"reference":["topbar"]}}
        self.manifest["cases"][0]["content_surface"] = surface
        self.write_manifest()
        for remote in (False, True):
            with self.subTest(remote=remote):
                self.config["task"] = "scoped-dev" if remote else "scoped-local"
                if remote:
                    self.design["external_checker"] = "live"
                else:
                    self.design.pop("external_checker")
                result = self.register()
                service = self.session._service(readonly=True)
                digest, frozen = service.history.contract(service.task)
                self.assertEqual(digest, result["contract"])
                self.assertEqual(result["design_scope"]["required_items"], ["design:one"])
                self.assertEqual([c["id"] for c in frozen["design_cases"]], ["one"])
                self.assertEqual(frozen["design_cases"][0]["content_surface"], surface)
                self.assertEqual(frozen["design_cases"][0]["excluded_regions"], [
                    {"reference_selector":"header.top", "target_selector":"header.host", "preserve_layout":True,
                     "region_id":"topbar"}])
                self.assertEqual(frozen["checklist"]["items"][0]["checker"], "live" if remote else "gargli-design")

    def test_same_item_id_once_in_both_environments(self):
        self.design.pop("external_checker")
        self.config["task"] = "ui-local"
        local = self.register()
        self.assertEqual(local["design_scope"]["required_items"], ["design:one"])
        self.assertEqual(local["items"], 1)
        self.design["external_checker"] = "live"
        self.config["task"] = "ui-dev"
        remote = self.register()
        self.assertEqual(remote["design_scope"]["required_items"], local["design_scope"]["required_items"])
        self.assertEqual(remote["items"], 1)
        self.assertNotEqual(remote["contract"], local["contract"])
        self.assertEqual(remote["time_budget"]["required_calls"], 3)
        self.assertEqual(remote["time_budget"]["required_seconds"], 51)
        preflight = self.session.call("gargli_status", {"preflight": True})
        self.assertEqual(preflight["design_scope"], remote["design_scope"])

    def test_generation_still_requires_reference_and_rejects_agent_routing(self):
        self.config.pop("design")
        with self.assertRaisesRegex(ValueError, "DESIGN_SOURCE_REQUIRED"):
            self.register()
        self.config["design"] = self.design
        alias = {"id": "design:one", "checker": "live", "case": "one", "expectation": "body matches",
                 "basis": "design", "evidence_requirements": ["case_result"]}
        for identifier in ("design:one", "different-id"):
            with self.subTest(identifier=identifier), self.assertRaises(ValueError):
                self.register(checklist={**CHECKLIST, "items": [dict(alias, id=identifier)]})

    def test_routing_requires_a_reviewed_deployment_bound_checker(self):
        for bad in (None, "", "unknown", "gargli-design", ["live"]):
            with self.subTest(checker=bad), self.assertRaises(ValueError):
                self.design["external_checker"] = bad
                self.register()
        self.design["external_checker"] = "live"
        del self.checker["service_binding"]
        with self.assertRaises(ValueError):
            self.register()
        self.checker["target_mode"] = "local-process"
        with self.assertRaises(ValueError):
            self.register()


# The trusted fixture derives per-case identity from the document it opened.
# The server supplies no checker code or expected case results.
LIVE_CHECKER = '''import json, os, sys
from pathlib import Path
from urllib.request import urlopen

sys.path.insert(0, sys.argv[1])
origin, mode = sys.argv[2:4]
if os.environ["GARGLI_SERVICE_PHASE"] == "identity":
    with urlopen(origin + "/identity", timeout=2) as response:
        sys.stdout.buffer.write(response.read())
else:
    from gargli.design_live import capture_case
    from playwright.sync_api import sync_playwright
    request = json.loads(Path(os.environ["GARGLI_DESIGN_REQUEST"]).read_bytes())
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        rows = []
        for case in request["cases"]:
            key = case["id"]
            context = browser.new_context(viewport=case["viewport"], device_scale_factor=1, reduced_motion="reduce",
                                          color_scheme="light", service_workers="block", timezone_id="UTC")
            page = context.new_page()
            identities = []
            def read_identity(response):
                identity = json.loads(response.headers["x-fixture-identity"])
                identities.append(identity)
                return identity
            def open_case(page, case):
                if mode == "earlier-document":
                    earlier = page.goto(origin + "/previous")
                    page.goto(origin + "/record")
                    return earlier
                document = page.goto(origin + "/record")
                if case["id"] == "one" and mode == "broken-css":
                    page.evaluate("""() => new Promise(resolve => {
                        const css = document.createElement('link')
                        css.rel = 'stylesheet'
                        css.href = '/missing.css'
                        css.onerror = () => resolve()
                        document.head.appendChild(css)
                    })""")
                if case["id"] == "one" and mode == "unattributed-stream":
                    page.evaluate("""() => new Promise(resolve => {
                        const socket = new WebSocket('ws://' + location.host + '/stream')
                        socket.onerror = () => resolve()
                    })""")
                if case["id"] == "one" and mode == "unattributed-events":
                    page.evaluate("""() => new Promise(resolve => {
                        const events = new EventSource('/events')
                        events.onmessage = () => { events.close(); resolve() }
                    })""")
                if mode in ("business-read", "mixed-response"):
                    page.evaluate("() => fetch('/business').then(response => response.json())")
                # Returning the shell alone cannot omit this business response.
                return document
            try:
                row = capture_case(request, key, page, open_case=open_case, identity_from_response=read_identity)
            except ValueError as error:
                expected = {"earlier-document": "live document",
                            "mixed-response": "Deployment identities differ"}.get(mode)
                unsupported_transport = mode in ("broken-css", "unattributed-stream", "unattributed-events") and key == "one"
                if not unsupported_transport and (expected is None or expected not in str(error)):
                    raise
                row = {"id": key, "status": "UNVERIFIED",
                       "observed": "The live measurements could not be attributed to a complete deployment response."}
            if key == "one":
                if mode == "bare":
                    row = {"id": key, "status": "PASS", "observed": "matches", "service_identity": identities[0]}
                elif mode == "wrong-nonce":
                    row["design_observation"]["nonce"] = "f" * 64
                elif mode == "wrong-case":
                    row["design_observation"]["case_sha256"] = "1" * 64
                elif mode == "changed-packet":
                    row["design_observation"]["packet_sha256"] = "e" * 64
                elif mode == "missing-attribution":
                    row.pop("service_identity")
            rows.append(row)
            context.close()
        print(json.dumps({"cases": rows}))
        browser.close()
'''


class LocalDeploymentHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests_seen.append(self.path)
        if self.path == "/identity":
            payload = json.dumps({"service_identity": self.server.probes.pop(0)}).encode()
            content_type = "application/json"
        elif self.path in ("/previous", "/record"):
            payload = self.server.html.encode()
            content_type = "text/html; charset=utf-8"
        elif self.path in ("/missing.css", "/stream"):
            # No HTTP response was received. A status-code-only check misses this case.
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        elif self.path == "/events":
            payload, content_type = b"data: updated\n\n", "text/event-stream"
        elif self.path == "/business":
            payload, content_type = b'{"count":1}', "application/json"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        if self.path in ("/previous", "/record"):
            self.send_header("X-Fixture-Identity", json.dumps(self.server.document_identity))
        if self.path == "/business":
            self.send_header("X-Fixture-Identity", json.dumps(self.server.business_identity))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install Gargli's design extra")
class ExternalDesignBrowser(DesignProject, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.server = HTTPServer(("127.0.0.1", 0), LocalDeploymentHandler)
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.server.requests_seen = []
        self.identity = {"service": self.binding["service"], "environment": self.binding["environment"],
                         "deployment_kind": self.binding["deployment_kind"], "instance": INSTANCE,
                         "deployment": DEPLOYMENT, "snapshot": inputs.inventory(self.root, ["product"])}
        (self.root / "checks/check.py").write_text(LIVE_CHECKER)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        source = str(Path(__file__).resolve().parents[1])
        self.checker["argv"] += [source, self.origin, "normal"]

    def observe(self, *, html=HTML, mode="normal", response_identity=None, after=None):
        # Vary the operation under test without mutating any registered baseline.
        self.config["task"] = f"experiment-{len(self.server.requests_seen)}"
        self.checker["argv"][-1] = mode
        self.server.html = html
        self.server.document_identity = self.identity if response_identity is None else response_identity
        self.server.business_identity = (dict(self.identity, instance="e" * 64)
                                         if mode == "mixed-response" else self.identity)
        self.server.probes = [self.identity, self.identity if after is None else after]
        self.register()
        self.assertEqual(self.registered["snapshot"], self.identity["snapshot"])
        with patch("gargli.design_runner.run", side_effect=AssertionError("ran local target")):
            return self.submit()

    def test_live_match_is_one_official_result_with_response_identity(self):
        run = self.observe()
        self.assertEqual(run["current_verdict"], "PASSED", run["result"])
        rows = run["result"]["items"]
        self.assertEqual([(r["id"], r["status"], r["checker"]) for r in rows], [("design:one", "PASS", "live")])
        self.assertEqual(rows[0]["service_attribution"], {"reason": "VERIFIED", "identity": self.identity})
        [witness] = rows[0]["external_design"]["response_evidence"]
        self.assertEqual(witness, {"url_sha256": hashlib.sha256((self.origin + "/record").encode()).hexdigest(),
                                   "resource_type": "document", "status": 200, "service_identity": self.identity})
        visual = rows[0]["visual_evidence"]
        self.assertEqual(visual["reference_sha256"], visual["current_sha256"])
        self.assertTrue(visual["geometry_within_tolerance"])
        self.assertTrue(visual["controls_match"])
        receipt = run["result"]["receipts"]["live"]["service_binding"]
        self.assertEqual(receipt["before"], {"reason": "VERIFIED", "identity": self.identity})
        self.assertEqual(receipt["after"], receipt["before"])
        self.assertEqual(run["result"]["service_observation_scope"], "during_run_only")
        observations = list(self.server.requests_seen)
        self.assertEqual(observations.count("/identity"), 2)
        self.assertIn("/record", observations)
        reread = self.session.call("gargli_status", {"run_id": run["run_id"]})
        self.assertEqual(reread["result"], run["result"])
        self.assertEqual(self.submit()["run_id"], run["run_id"])
        self.assertEqual(self.server.requests_seen, observations)

    def test_each_business_response_is_attributed_even_when_checker_returns_only_the_document(self):
        run = self.observe(mode="business-read")
        self.assertEqual(run["current_verdict"], "PASSED")
        [row] = run["result"]["items"]
        witnesses = row["external_design"]["response_evidence"]
        self.assertEqual({(w["resource_type"], w["url_sha256"]) for w in witnesses},
                         {(kind, hashlib.sha256((self.origin + path).encode()).hexdigest())
                          for kind, path in (("document", "/record"), ("fetch", "/business"))})
        self.assertTrue(all(w["service_identity"] == self.identity for w in witnesses))

    def test_live_pixels_and_control_semantics_grade_even_when_local_html_matches(self):
        failures = (("body{height:100vh}", "body{height:100vh;background:#124}", "pixels"),
                    ("body{height:100vh}", "body{height:100vh;position:relative;top:8px}", "geometry"),
                    ('id="review"', 'role="link" id="review"', "controls"))
        for old, new, axis in failures:
            with self.subTest(axis=axis):
                run = self.observe(html=HTML.replace(old, new))
                self.assertEqual(run["current_verdict"], "CHANGES_REQUIRED", run["result"])
                [row] = run["result"]["items"]
                self.assertEqual((row["id"], row["status"]), ("design:one", "FAIL"))
                visual = row["visual_evidence"]
                if axis == "controls":
                    self.assertEqual(visual["changed_pixels"], 0)
                    self.assertFalse(visual["controls_match"])
                elif axis == "geometry":
                    self.assertFalse(visual["geometry_within_tolerance"])
                else:
                    self.assertGreater(visual["changed_pixels"], 0)
                self.assertEqual(row["service_attribution"]["identity"], self.identity)

    def test_preserved_host_and_full_content_raster_use_the_registered_live_case(self):
        (self.root / "request.txt").write_text("Exclude the top bar.")
        self.manifest["regions"].append({"id":"topbar", "label":"Top bar", "aliases":[],
                                         "reference_selector":"header", "target_selector":"header"})
        self.manifest["cases"].append(dict(SCOPE, id="top", region="topbar",
                                           reference_selector="header", target_selector="header"))
        case = self.manifest["cases"][0]
        case["content_surface"] = {"reference_selector":"main", "target_selector":"#business",
                                   "preserve_regions":["topbar"]}
        case["geometry_tolerance_px"] = 0
        self.write_manifest()

        def page(tag, shell_width, marker_right):
            # Both retained panes are 200px. Only the target overflows the
            # 240px viewport. A defect on that right edge must still be scored.
            return (f'<!doctype html><style>body{{margin:0;display:flex}}'
                    f'header{{flex:none;width:{shell_width}px;height:90px;background:gray}}'
                    '#business{position:relative;flex:none;width:200px;height:90px;background:white}'
                    f'i{{position:absolute;right:{marker_right}px;top:0;width:5px;height:12px;background:red}}'
                    f'</style><header>Host</header><{tag} id="business"><button>Review</button><i></i></{tag}>')

        (self.root / case["reference"]).write_text(page("main", 18, 0))
        for edge_offset, verdict in ((0, "PASS"), (1, "FAIL")):
            with self.subTest(edge_offset=edge_offset):
                run = self.observe(html=page("section", 60, edge_offset))
                row, = run["result"]["items"]
                self.assertEqual(row["id"], "design:one")
                self.assertEqual(row["status"], verdict, row)
                visual = row["visual_evidence"]
                self.assertEqual(visual["position_space"], {"reference":"content", "current":"content"})
                self.assertEqual(visual["viewport"]["width"], 200)
                self.assertEqual(visual["changed_pixels"] > 0, edge_offset != 0)
                self.assertEqual(row["service_attribution"]["identity"], self.identity)

    def test_deployed_fixed_overlay_uses_the_same_position_space_as_local_capture(self):
        from test_gargli_design_geometry import dialog_page

        case = self.manifest["cases"][0]
        case.update(reference_selector=".panel", target_selector=".panel",
                    actions=[dict(kind="click", reference_selector=".trigger", target_selector=".trigger")])
        self.manifest["regions"][0]["surface_root"] = {"reference_selector": ".panel", "target_selector": ".panel"}
        (self.root / case["reference"]).write_text(dialog_page())
        self.write_manifest()
        for options, verdict, space in (({}, "PASS", "viewport"), ({"top": 75}, "FAIL", "viewport"),
                                        ({"position": "absolute"}, "UNVERIFIED", "document")):
            with self.subTest(options=options):
                run = self.observe(html=dialog_page(1158, **options))
                row, = [r for r in run["result"]["items"] if r["id"] == "design:one"]
                self.assertEqual(row["status"], verdict, row)
                self.assertEqual(row["visual_evidence"]["position_space"],
                                 {"reference": "viewport", "current": space})
                self.assertEqual(row["service_attribution"]["identity"], self.identity)
                receipt = run["result"]["receipts"]["live"]["service_binding"]
                self.assertEqual(receipt["before"], {"reason": "VERIFIED", "identity": self.identity})
                self.assertEqual(receipt["before"], receipt["after"])

    def test_frozen_pixel_limit_is_inclusive_in_deployed_design_grade(self):
        self.manifest["cases"][0]["max_changed_fraction"] = 0.01
        self.write_manifest()
        # At 240×180, a uniform 36×12 region is exactly 1% of all scored pixels.
        style = 'body::after{content:"";position:absolute;bottom:0;left:0;width:%dpx;height:12px;background:black}'
        for width, expected in ((36, "PASS"), (37, "FAIL")):
            with self.subTest(width=width):
                deployed = HTML.replace("</style>", (style % width) + "</style>")
                [row] = self.observe(html=deployed)["result"]["items"]
                self.assertEqual(row["status"], expected)
                self.assertEqual(row["visual_evidence"]["changed_pixels"], width * 12)

    def test_stale_and_unverifiable_observations_cannot_certify_a_design(self):
        scenarios = [
            ({"mode": "bare"}, "DESIGN_EXTERNAL_NOT_OBSERVED"),
            ({"mode": "wrong-nonce"}, "DESIGN_EXTERNAL_NOT_OBSERVED"),
            ({"mode": "wrong-case"}, "DESIGN_EXTERNAL_NOT_OBSERVED"),
            ({"mode": "changed-packet"}, "DESIGN_EXTERNAL_NOT_OBSERVED"),
            ({"mode": "missing-attribution"}, "SERVICE_SNAPSHOT_UNVERIFIED"),
            ({"mode": "earlier-document"}, "SERVICE_SNAPSHOT_UNVERIFIED"),
            ({"mode": "mixed-response"}, "SERVICE_SNAPSHOT_UNVERIFIED"),
            ({"response_identity": dict(self.identity, instance="d" * 64)}, "SERVICE_SNAPSHOT_MISMATCH"),
            ({"after": dict(self.identity, instance="d" * 64)}, "SERVICE_SNAPSHOT_INSTANCE_CHANGED"),
            ({"after": dict(self.identity, deployment="b" * 64)}, "SERVICE_SNAPSHOT_CHANGED")]
        for scenario, expected_code in scenarios:
            with self.subTest(scenario=scenario):
                run = self.observe(**scenario)
                [row] = run["result"]["items"]
                self.assertEqual((row["id"], row["status"]), ("design:one", "UNVERIFIED"))
                self.assertEqual(row["code"], expected_code)
                self.assertNotIn("visual_evidence", row)
                self.assertNotIn("progress_metrics", row)
                self.assertNotEqual(run["current_verdict"], "PASSED")

    def test_bad_design_evidence_leaves_sibling_case_verified(self):
        self.manifest["cases"].append(dict(SCOPE, id="two", viewport={"width": 260, "height": 180}))
        self.write_manifest()
        run = self.observe(mode="changed-packet")
        results = {r["id"]: (r["status"], r["code"]) for r in run["result"]["items"]}
        self.assertEqual(results["design:one"], ("UNVERIFIED", "DESIGN_EXTERNAL_NOT_OBSERVED"))
        self.assertEqual(results["design:two"][0], "PASS")
        self.assertNotEqual(run["current_verdict"], "PASSED")
        self.assertEqual(self.server.requests_seen.count("/record"), 2)

    def test_failed_dependency_or_unattributed_stream_blocks_only_the_affected_case(self):
        self.manifest["cases"].append(dict(SCOPE, id="two", viewport={"width": 260, "height": 180}))
        self.write_manifest()
        for mode, route in (("broken-css", "/missing.css"), ("unattributed-stream", "/stream"),
                            ("unattributed-events", "/events")):
            with self.subTest(mode=mode):
                run = self.observe(mode=mode)
                results = {r["id"]: r for r in run["result"]["items"]}
                self.assertIn(route, self.server.requests_seen)
                self.assertEqual(results["design:one"]["status"], "UNVERIFIED")
                self.assertEqual(results["design:one"]["code"], "SERVICE_SNAPSHOT_UNVERIFIED")
                self.assertEqual(results["design:two"]["status"], "PASS")
                self.assertNotEqual(run["current_verdict"], "PASSED")
