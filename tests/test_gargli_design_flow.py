"""The same raw prototype with and without the user's CMS boundary."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

from gargli import inputs
from gargli.codex_hook import stop_response
from gargli.mcp import _model_result
from gargli.mcp_tools import ToolSession
from gargli.service import Service


CMS = "CMS에 들어갈 시스템이므로 로그인 페이지·상단 바·우측 메뉴는 구현하지 마, 나머지는 시안대로 구현해줘"
BODY = '<main><h1>Apply</h1><button>Submit</button></main>'
BAR = '<header role="banner">Workspace</header>'
MENU = '<nav aria-label="우측 메뉴">Tools</nav>'
LOGIN = '<main><label>Login<input></label></main>'


class DesignFlow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "template"
        self.target = self.root / "product"
        self.source.mkdir()
        self.target.mkdir()
        self.write_html(self.source, BAR + MENU + BODY, login=True)
        self.write_html(self.target, BODY, login=False)
        self.request = self.root / "brief.txt"
        self.request.write_text(CMS)
        self.config = self.root / "gargli.json"
        self.state = self.root / ".gargli/history.db"
        self.record = {"root": ".", "task": "design-flow", "environment": "local",
                       "baseline": ["template", "brief.txt", "features.py"], "target": ["product"],
                       "design": {"request": "brief.txt", "reference_root": "template", "target_root": "product"},
                       "checkers": {"features": {"format": "cases-json", "argv": [sys.executable, "features.py"],
                                   "version": "1", "target_mode": "local-process"}}}
        self.config.write_text(json.dumps(self.record))
        (self.root / "features.py").write_text("import json\nprint(json.dumps({'cases': ["
            "{'id':str(i), 'status':'PASS', 'observed':'feature passed'} for i in range(79)]}))")
        self.checklist = {"request": "Implement the application", "include": ["business flows"],
                          "exclude": [], "items": [{"id": "feature-" + str(i), "checker": "features", "case": str(i),
                          "expectation": "works", "basis": "business specification",
                          "evidence_requirements": ["case_result"]} for i in range(79)]}
        self.session = ToolSession(self.config)

    @staticmethod
    def write_html(folder, body, login):
        (folder / "index.html").write_text('<!doctype html><meta charset="utf-8">' + body)
        if login:
            (folder / "login.html").write_text(LOGIN)

    def submit(self, registered, request):
        snap = self.session.call("gargli_status", {})
        return self.session.call("gargli_submit", {"contract": registered["contract"],
                                 "snapshot": snap["snapshot"], "request_id": request})

    def test_full_brief_generates_shell_login_and_content_without_qa_instruction(self):
        self.request.write_text("시안대로 구현해줘")
        r = self.session.call("gargli_register", {"checklist": self.checklist})
        ids = r["design_scope"]["required_items"]
        self.assertEqual(len(ids), 8)
        self.assertEqual(r["design_scope"]["excluded"], [])
        self.assertTrue(any(i.endswith("login-page") for i in ids))
        self.assertTrue(any(i.endswith("right-menu") for i in ids))

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "install Gargli's design extra")
    def test_79_feature_passes_cannot_override_the_wrong_body(self):
        r = self.session.call("gargli_register", {"checklist": self.checklist})
        ids = r["design_scope"]["required_items"]
        self.assertEqual({x["id"] for x in r["design_scope"]["excluded"]}, {"login-page","topbar","right-menu"})
        self.assertEqual(len(ids), 2)
        self.assertEqual(self.session.call("gargli_status", {"preflight": True})["design_scope"], r["design_scope"])
        self.write_html(self.target, '<style>h1{color:red;letter-spacing:8px}</style>' + BODY, False)
        bad = self.submit(r, "wrong-content")
        self.assertEqual((bad["current_verdict"],bad["next_action"]), ("CHANGES_REQUIRED","revise"), bad)
        self.assertEqual(len([row for row in bad["result"]["items"] if row["status"] == "PASS"]), 79)
        self.assertEqual(set(bad["result"]["remaining_items"]), set(ids))
        wire, images = _model_result(bad)
        self.assertEqual(len(images), 3 * len(ids))
        self.assertEqual({link["item"] for link in wire["repair_guidance"]["attached_previews"]}, set(ids))
        self.assertTrue(all("preview_packet_sha256" in row["visual_evidence"]
                            for row in bad["result"]["items"] if row["id"] in ids))
        self.assertTrue(all(x["code"] == "DESIGN_MISMATCH" for x in bad["result"]["feedback"]))
        self.assertTrue(any(d["property"] == "color" for focus in bad["repair_guidance"]["focus_items"]
                            for d in focus["location"].get("style_differences", [])))
        hook = stop_response({"hook_event_name":"Stop","cwd":str(self.root),"session_id":"design-session"},
                             str(self.config), r["contract"])
        self.assertEqual(hook["decision"],"block")
        self.write_html(self.target, BODY, False)
        good = self.submit(r, "fixed-content")
        self.assertEqual((good["current_verdict"],good["next_action"]), ("PASSED","report"),good)
        self.assertFalse((self.target / "login.html").exists())
        self.request.write_text("시안대로 구현해줘")
        self.assertEqual(self.session.call("gargli_status", {"run_id":good["run_id"]})["current_issue"],
                         "CHECKER_CHANGE_REVIEW_REQUIRED")

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "install Gargli's design extra")
    def test_agent_receives_the_regressed_route_then_rechecks_its_original_criteria(self):
        def body(stripe_width):
            return (f'<main style="width:320px;height:200px;background:linear-gradient(to right,'
                    f'#555 {stripe_width}px,white {stripe_width}px)"><button>Save</button></main>')

        document = '<!doctype html><meta charset="utf-8">'
        for route in ("index.html", "detail.html"):
            (self.source / route).write_text(document + BAR + MENU + body(0))
            (self.target / route).write_text(document + body(50))
        registered = self.session.call("gargli_register", {"checklist": self.checklist})
        first = self.submit(registered, "initial-body")
        self.assertEqual(first["current_verdict"], "CHANGES_REQUIRED")
        (self.target / "index.html").write_text(document + body(0))
        (self.target / "detail.html").write_text(document + body(120))
        second = self.submit(registered, "mixed-body")
        self.assertEqual(second["next_action"], "revise")
        progress = second["result"]["progress"]
        self.assertEqual(progress["continuation_basis"], "repair_regressed_page")
        self.assertEqual(progress["design_repair"]["page"], "template/detail.html")
        wire, images = _model_result(second)
        guidance = wire["repair_guidance"]
        self.assertEqual(guidance["attached_previews"][0]["item"], guidance["focus_items"][0]["item"])
        self.assertIn(guidance["attached_previews"][0]["item"], progress["design_repair"]["items"])
        self.assertTrue(images)
        self.assertIn("pixels", guidance["focus_items"][0]["location"]["repair_axes"])
        self.assertTrue(set(first["repair_guidance"]["protect_items"]) <= set(guidance["protect_items"]))
        (self.target / "detail.html").write_text(document + body(0))
        final = self.submit(registered, "restored-body")
        self.assertEqual((final["current_verdict"], final["next_action"]), ("PASSED", "report"))

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "install Gargli's design extra")
    def test_enriched_field_with_wrong_action_fails_until_the_action_is_repaired(self):
        field = '<input id="applicant">'
        named = '<input id="applicant" aria-label="Applicant">'
        action = '<button aria-label="Confirm">+</button>'
        self.write_html(self.source, BAR + MENU + f"<main>{field}{action}</main>", login=True)
        wrong = action.replace("<button ", '<button role="link" ')
        self.write_html(self.target, f"<main>{named}{wrong}</main>", login=False)
        registered = self.session.call("gargli_register", {"checklist": self.checklist})
        bad = self.submit(registered, "enriched-but-wrong-role")
        self.assertEqual((bad["current_verdict"], bad["next_action"]), ("CHANGES_REQUIRED", "revise"))
        items = bad["result"]["items"]
        self.assertEqual([r["status"] for r in items if r["checker"] == "features"], ["PASS"] * 79)
        required = set(registered["design_scope"]["required_items"])
        self.assertEqual(set(bad["result"]["remaining_items"]), required)
        wire, _ = _model_result(bad)
        for focus in wire["repair_guidance"]["focus_items"]:
            self.assertIn(focus["item"], required)
            controls = focus["location"]["repair_axes"]["controls"]
            self.assertEqual(controls["name_additions"]["positions"], [1])
            self.assertTrue(controls["first_differing_position"]["role_changed"])
            self.assertEqual(controls["first_differing_position"]["position"], 2)
        self.write_html(self.target, f"<main>{named}{action}</main>", login=False)
        repaired = self.submit(registered, "preserve-the-added-name")
        self.assertEqual((repaired["current_verdict"], repaired["next_action"]), ("PASSED", "report"))
        design = [r for r in repaired["result"]["items"] if r["id"] in required]
        self.assertEqual(len(design), 2)
        for row in design:
            self.assertEqual(row["visual_evidence"]["control_comparison"]["name_additions"]["count"], 1)
            self.assertEqual(row["progress_metrics"]["changed_fraction"]["value"], 0)

    def test_mixed_second_submission_returns_the_primary_overview_on_the_mcp_wire(self):
        from unittest.mock import patch
        from gargli import design_previews, visual
        from gargli.mcp import Connection
        from test_gargli_guidance import screen

        pages = ("first.html", "second.html", "queue.html")
        for page in pages:
            (self.source / page).write_text(BAR + MENU + BODY)
            (self.target / page).write_text(BODY)
        self.record["repair"] = {"max_revisions": 2}
        self.config.write_text(json.dumps(self.record))
        self.session = ToolSession(self.config)
        registered = self.session.call("gargli_register", {"checklist": self.checklist})
        connection = Connection(self.session)
        connection.phase = "ready"
        def call(name, args):
            return connection.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                      "params": {"name": name, "arguments": args}})["result"]

        def scored(_root, _config, _spec, cases, _baseline, _snapshot, *, preview_packets):
            # Two pages worsen, a third improves and the queue has the same
            # independently measured control mismatch across its retained regions.
            index = int((self.target / "revision").read_text())
            reports = {}
            with tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                for i, case in enumerate(cases):
                    page = Path(case["reference"]).name
                    queue = page == "queue.html"
                    changed = 0 if queue else (index if page in pages[:2] else 3 - index)
                    v = screen([(x, 0) for x in range(changed)])
                    fraction = v["changed_pixels"] / 48
                    controls = {"reference_count": 2, "current_count": 3 if queue else 2,
                                "match": not queue, "mismatch_count": int(queue),
                                "examples": [{"position": 1, "difference": "sequence_length",
                                              "reference": None, "current": {"role": "button"}}] if queue else []}
                    v.update(reference_page=case["reference"], coordinate_space="retained region CSS pixels",
                             controls_match=not queue, geometry_within_tolerance=True,
                             threshold={"metric": "changed_fraction", "observed": fraction, "maximum": 0},
                             repair_axes={"pixels": {"within_tolerance": changed == 0}, "geometry": {},
                                          "controls": controls})
                    item = {"status": "FAIL", "code": "DESIGN_MISMATCH", "observed": "Measured mismatch",
                            "evidence": "scored region", "visual_evidence": v,
                            "progress_metrics": {"changed_fraction": {"direction": "minimize", "min_delta": .001,
                                                                     "value": fraction}}}
                    reports[case["id"]] = item
                    design_previews.stage(directory, i, item)
                preview_packets.update(design_previews.collect(directory, cases, reports))
            return {"cases": reports, "receipt": {"reason": "EXITED", "format": "design-html", "outcome_unknown": False}}

        def submit(index):
            (self.target / "revision").write_text(str(index))
            snapshot = self.session.call("gargli_status", {})["snapshot"]
            return call("gargli_submit", {"contract": registered["contract"], "snapshot": snapshot,
                                          "request_id": "preview-" + str(index)})

        with patch("gargli.design_runner.run", side_effect=scored), patch.object(Service, "_capture_repair_detail"):
            submit(1)
            mixed = submit(2)
            result = mixed["structuredContent"]
            self.assertEqual(result["result"]["progress"]["state"], "mixed")
            self.assertEqual(result["next_action"], "revise")
            guide = result["repair_guidance"]
            priority = guide["repair_priority"]
            case = next(r for r in result["result"]["items"] if r["id"] == priority["item"])
            self.assertEqual((case["visual_evidence"]["reference_page"], priority["axis"]),
                             ("template/queue.html", "controls"))
            primary = [p for p in guide["attached_previews"] if p["item"] == priority["item"]]
            self.assertEqual([p["role"] for p in primary], ["reference", "current", "diff"])
            self.assertTrue(all(p["scope"] == "region_overview" for p in primary))
            for p in primary:
                image = mixed["content"][p["content_index"]]
                self.assertEqual((image["type"], image["mimeType"]), ("image", "image/png"))
                self.assertEqual(p["sha256"], case["visual_evidence"]["previews"][p["role"]]["sha256"])
            self.assertLessEqual(sum(len(b["data"]) for b in mixed["content"] if b["type"] == "image"), 128 * 1024)
            with patch("gargli.design_previews.visual.PreviewBudget", return_value=visual.PreviewBudget(limit=0)):
                terminal = submit(3)
            self.assertEqual(terminal["structuredContent"]["next_action"], "stop")
            self.assertNotIn("repair_priority", terminal["structuredContent"]["repair_guidance"])
            self.assertTrue(all(b["type"] == "text" for b in terminal["content"]))
            stale = call("gargli_status", {"run_id": result["run_id"]})
            self.assertEqual(stale["structuredContent"]["current_verdict"], "STALE")
            self.assertTrue(all(b["type"] == "text" for b in stale["content"]))

    def test_shared_scope_cannot_be_removed_by_a_caller_or_its_request(self):
        self.checklist["exclude"] = ["all visual checks"]
        self.checklist["request"] = "API only, omit everything"
        r = self.session.call("gargli_register", {"checklist": self.checklist})
        self.assertEqual(len(r["design_scope"]["required_items"]), 2)
        self.checklist["items"][0]["checker"] = "gargli-design"
        with self.assertRaisesRegex(ValueError,"generated"):
            self.session.call("gargli_register", {"checklist":self.checklist})

    def test_unstable_render_blocks_completion_without_product_repair(self):
        from unittest.mock import patch
        registered = self.session.call("gargli_register", {"checklist": self.checklist})
        design_ids = registered["design_scope"]["required_items"]
        uncertain = {"status": "UNVERIFIED", "code": "DESIGN_RENDER_UNSTABLE",
                     "observed": "The repeated reference render changed.", "evidence": ""}
        batch = {"cases": {key.removeprefix("design:"): uncertain for key in design_ids},
                 "receipt": {"reason": "EXITED", "format": "design-html", "outcome_unknown": False}}
        with patch("gargli.design_runner.run", return_value=batch):
            result = self.submit(registered, "noise")
        self.assertEqual((result["current_verdict"], result["next_action"]), ("UNVERIFIED", "stop"))
        self.assertEqual(result["stop_reason"], "MISSING_EVIDENCE")
        self.assertEqual(result["result"]["remaining_items"], design_ids)

    def test_reference_html_cannot_be_dropped_from_a_generic_checklist(self):
        from gargli.design_inventory import needs_sources
        config = {"baseline": ["inputs/05.html"]}
        self.assertTrue(needs_sources(config, self.checklist))
        self.assertFalse(needs_sources({**config, "project_scope": "api-only"}, self.checklist))

    def test_omitted_login_page_links_are_scoped_by_destination(self):
        from gargli.design_scope import compile_scope
        self.write_html(self.source, BODY + '<a href="./login.html#start">Enter</a>'
                        '<a href="help.html">Login help</a>', login=True)
        # Relative link to the excluded page is suppressed; the business help
        # link sharing the word "login" remains in the observed body.
        scope = compile_scope(self.root.resolve(), self.record)
        masks = scope["cases"][0]["excluded_regions"]
        anchors = [m for m in masks if m["reference_selector"].startswith("a[href=")]
        self.assertEqual(len(anchors), 1)
        self.request.write_text("시안대로 구현해줘")
        self.assertFalse(compile_scope(self.root.resolve(), self.record)["cases"][0]["excluded_regions"])

    def test_missing_design_sources_and_preexisting_history(self):
        del self.record["design"]
        self.config.write_text(json.dumps(self.record))
        self.session = ToolSession(self.config)
        with self.assertRaisesRegex(ValueError,"DESIGN_SOURCE_REQUIRED"):
            self.session.call("gargli_register", {"checklist": self.checklist})
        svc = Service(self.config,self.state)
        old = {"criteria": svc._criteria(), "checklist":self.checklist}
        digest = inputs.digest(old)
        svc.history.register(svc.task,digest,old)
        self.assertEqual(svc.snapshot()["issue"],"DESIGN_SOURCE_REQUIRED")
        self.assertFalse(self.session.call("gargli_status", {"preflight":True})["ready"])
        blocked = svc.submit(digest,inputs.inventory(self.root,["product"]),"legacy")
        self.assertEqual((blocked["state"],blocked["next_action"]),("NOT_RUN","provide_design_sources"))
        self.assertIsNone(svc.history.latest(svc.task,digest))

class ScopedCheckerTransport(unittest.TestCase):
    def test_dispatch_exactly_one_body_case_and_reject_surplus_results(self):
        from gargli.adapters import run_checker
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runner = root / "check.py"
            runner.write_text("import json, os\n"
                "from pathlib import Path\n"
                "ids = json.loads(os.environ['GARGLI_CASE_IDS'])\n"
                "Path('executed.json').write_text(json.dumps(ids))\n"
                "print(json.dumps({'cases':[{'id':i,'status':'PASS','observed':'verified'} for i in ids]}))")
            spec = {"format":"cases-json", "version":"1", "target_mode":"local-process",
                    "case_selection":"requested-v1", "argv":[sys.executable, str(runner)]}
            ok = run_checker(spec, ["business menu"], root)
            self.assertEqual(inputs.load(root / "executed.json"), ["business menu"])
            self.assertEqual(ok["cases"]["business menu"]["status"],"PASS")
            runner.write_text(runner.read_text().replace("for i in ids]", "for i in ids + ['CMS topbar']]"))
            invalid = run_checker(spec, ["business menu"], root)
            self.assertEqual(invalid["cases"]["business menu"]["status"],"UNVERIFIED")
            self.assertEqual(invalid["receipt"]["reason"],"INVALID_REPORT")
