"""Start at a real control, navigate, then attribute the roster to its actual deployment."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import gargli
from gargli.design_state_service import request_fingerprint
from gargli.mcp_tools import ToolSession
import test_deployed_state_flow as deployed


def page(href):
    return (f'<!doctype html><meta charset="utf-8"><body data-state="initial" data-ready="yes">'
            f'<a href="{href}">Open roster</a></body>')


class NavigationIssuer(deployed.FixtureHTTP):
    def do_GET(self):
        server = self.server
        if server.member["service"] == "cms" and self.path == "/screen/initial":
            server.hits.append(self.path)
            target = "/roster?notice=" + ("different" if server.mode == "wrong-query" else "summer") + "#list"
            html = page(target)
            style = f'<link rel="stylesheet" href="{server.origins["static"]}/blank.css">'
            if server.mode in ("spa", "preloaded"):
                start = "e.preventDefault();history.pushState(null,'',e.currentTarget.href);"
                fetch = f"fetch('{server.origins['sis']}/records?notice=summer').then(r=>r.json())"
                if server.mode == "preloaded":
                    html += f"<script>window.preloaded={fetch}</script>"
                    fetch = "window.preloaded"
                html += ("<script>document.querySelector('a').onclick=e=>{" + start + fetch +
                         ".then(rows=>document.body.innerHTML='<div id=jur>Town</div>'+"
                         "rows.map(id=>'<li>'+id+'</li>').join(''))};</script>")
            self.reply((html + style).encode(), "text/html", observe=True)
        elif server.member["service"] == "cms" and self.path.startswith("/roster?"):
            server.hits.append(self.path)
            data = server.origins["sis"] + "/records?notice=summer"
            html = ("<!doctype html><div id=jur>Town</div><ul></ul><script>fetch(" + json.dumps(data) +
                    ").then(r=>r.json()).then(rows=>{document.querySelector('ul').innerHTML="
                    "rows.map(id=>'<li>'+id+'</li>').join('')});</script>")
            if server.mode in ("select-options", "changed-option"):
                html = ("<div id=jur>Town</div><select id=roster></select><script>fetch(" + json.dumps(data) +
                        ").then(r=>r.json()).then(ids=>{const roster=document.querySelector('#roster');"
                        "for(const id of ids)roster.add(new Option('Record '+id,id));"
                        + ("roster.options[0].disabled=true;" if server.mode=="changed-option" else "") +
                        "})</script>")
            self.reply(html.encode(), "text/html", observe=True)
        elif server.member["service"] == "sis" and self.path == "/records?notice=summer":
            server.hits.append(self.path)
            ids = ["B","A"] if server.mode == "wrong-order" else ["A","B"]
            self.reply(json.dumps(ids).encode(), "application/json", observe=True)
        elif server.member["service"] == "static" and self.path == "/blank.css":
            server.hits.append(self.path)
            self.reply(b"/* retained build */", "text/css", observe=True)
        else:
            super().do_GET()


@unittest.skipUnless(importlib.util.find_spec("playwright"), "requires Chromium")
class NavigationDelivery(unittest.TestCase):
    def exercise(self, mode):
        fixture = deployed.DeployedRequiredStates()
        self.addCleanup(fixture.doCleanups)
        with patch.object(deployed, "FixtureHTTP", NavigationIssuer):
            fixture.setUp()
        for server in fixture.servers.values():
            server.mode = mode
        source = fixture.root / "reference/form.html"
        source.write_text(page("form.html?paper=all#list") +
                          "<script>if(location.search)document.body.innerHTML='<div id=jur>Town</div><li>A</li><li>B</li>'</script>")
        option_list=mode in ("select-options","changed-option")
        if option_list:
            source.write_text(page("form.html?paper=all#list") +
                """<script>if(location.search){document.body.innerHTML='<div id=jur>Town</div><select id=roster></select>';
                for(const id of ['A','B'])document.querySelector('#roster').add(new Option('Record '+id,id));}</script>""")
        initial = fixture.manifest["cases"][0]
        fixture.manifest["cases"] = [initial]
        fixture.manifest["requirements"] = [{"id":"ROSTER","states":[{"case":"initial","kind":"screen"}]}]
        destination = {"kind":"navigation","mode":"document","url":"form.html?paper=all#list",
                       "jurisdiction":{"selector":"#jur","text":"Town"},
                       "records":{"selector":"li","values":["A","B"]}}
        if option_list:
            destination["records"]={"kind":"select-options","selector":"#roster",
                "options":[{"label":"Record "+v,"value":v,"disabled":False,"hidden":False} for v in ("A","B")]}
        side = {"selector":"a","position":1,"role":"link","name":"Open roster","visible_text":"Open roster",
                "kind":"activate","key":"Enter","outcome":destination}
        target = copy.deepcopy(side)
        target["outcome"].update(mode="spa" if mode in ("spa","preloaded") else "document",
                                 url="/roster?notice=summer#list")
        fixture.manifest["control_contracts"] = [{"id":"go-to-roster","parent":"ROSTER","case":"initial",
                 "reference_sha256":deployed.digest(source.read_bytes()),"reference":side,"target":target}]
        definition = fixture.binding["component_set"]
        routes = {"initial-page":("cms","/screen/initial","document"), "style":("static","/blank.css","stylesheet"),
                  "rows":("sis","/records","fetch")}
        if target["outcome"]["mode"] == "document":
            routes["landing"] = ("cms","/roster","document")
        definition["routes"] = {key:{"member":member,"origin":fixture.servers[member].origin,"path":path,
                                     "resource_types":[kind]} for key,(member,path,kind) in routes.items()}
        arrivals = {key:[request_fingerprint("GET", fixture.servers[member].origin + path + "?notice=summer")]
                    for key,(member,path,_) in routes.items() if key in ("landing","rows")}
        definition["required_routes"] = {"initial":list(routes)}
        definition["required_requests"] = {"initial":arrivals}
        definition["navigation"] = {"initial":{"control":"go-to-roster","source_documents":["initial-page"],
                                                "arrivals":arrivals}}
        fixture.checker["argv"][-2] = str(Path(gargli.__file__).resolve().parent.parent)
        # Keep errors from this synthetic collector visible in failing test output.
        collector = fixture.root / "checks/collect.py"
        collector.write_text(collector.read_text().replace("except ValueError as error:",
                    "except ValueError as error:\n                Path('fixture-diagnostic').write_text(__import__('traceback').format_exc())"))
        (fixture.root/"manifest.json").write_text(json.dumps(fixture.manifest))
        config = fixture.root/"gargli.json"
        config.write_text(json.dumps(fixture.conf))
        session = ToolSession(config)
        registration = session.call("gargli_register",{"checklist":{"request":"Review this screen",
                                     "include":["forms"],"exclude":[],"items":[]}})
        self.assertEqual(registration["items"], 1)
        result = session.call("gargli_submit", {"contract":registration["contract"],"snapshot":registration["snapshot"],
                                                "request_id":"navigation-"+mode})
        self.assertEqual(result["result"],session.call("gargli_status",{"run_id":result["run_id"]})["result"])
        item, = result["result"]["items"]
        self.assertEqual(item["id"],"ROSTER")
        state, = item["state_results"]
        diagnostic = fixture.root / "fixture-diagnostic"
        if diagnostic.exists():
            state = {**state, "synthetic_collector_error": diagnostic.read_text()}
        return state

    def test_distinct_landing_and_roster_are_bound_to_the_control(self):
        state = self.exercise("document")
        self.assertEqual((state["status"],state.get("changed_pixels")), ("PASS",0), state)
        self.assertEqual(len(state["deployment_observation"]["reviewed_navigation"]["arrivals"]), 2)

    def test_spa_uses_a_new_roster_response_after_the_key(self):
        state = self.exercise("spa")
        self.assertEqual(state["status"], "PASS", state)

    def test_preloaded_response_cannot_prove_a_new_spa_arrival(self):
        self.assertEqual(self.exercise("preloaded")["status"], "UNVERIFIED")

    def test_another_notice_cannot_certify_matching_roster(self):
        self.assertEqual(self.exercise("wrong-query")["status"], "UNVERIFIED")

    def test_wrong_order_in_real_sis_response_is_a_product_failure(self):
        state = self.exercise("wrong-order")
        self.assertEqual(state["status"], "FAIL", state)

    def test_deployed_folded_native_select_uses_its_actual_eligible_options(self):
        for mode,status in (("select-options","PASS"),("changed-option","FAIL")):
            with self.subTest(mode=mode):
                state=self.exercise(mode)
                self.assertEqual((state["status"],state.get("changed_pixels")),(status,0),state)
