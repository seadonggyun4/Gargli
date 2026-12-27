"""Actual CMS, stylesheet and SIS responses for an independently reviewed form."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import gargli
from gargli.mcp_tools import ToolSession
import test_deployed_state_flow as deployed
import test_form_contract_flow as form


class Issuer(deployed.FixtureHTTP):
    def do_GET(self):
        service = self.server.member["service"]
        if service == "cms" and self.path == "/screen/initial":
            data = self.server.origins["sis"] + "/form-data"
            style = self.server.origins["static"] + "/form.css"
            source = form.html(True, broken=self.server.mode == "wrong-row")
            source += f'<link rel="stylesheet" href="{style}"><script>fetch({json.dumps(data)})'
            source += """.then(r=>r.json()).then(d=>{
              document.querySelector('#name').value=d.name;
              document.body.dataset.state='initial';document.body.dataset.ready='yes'
            })</script>"""
            self.reply(source.encode(), "text/html", observe=True)
        elif service == "static" and self.path == "/form.css":
            self.reply(b"/* deployed style */", "text/css", observe=True)
        elif service == "sis" and self.path == "/form-data":
            self.reply(b'{"name":"First"}', "application/json", observe=True)
        else:
            super().do_GET()


@unittest.skipUnless(importlib.util.find_spec("playwright"), "requires Chromium")
class DeployedForm(unittest.TestCase):
    def exercise(self, mode):
        f=deployed.DeployedRequiredStates()
        self.addCleanup(f.doCleanups)
        with patch.object(deployed,"FixtureHTTP",Issuer):
            f.setUp()
        for server in f.servers.values():
            server.mode=mode
        filename=f.root/"reference/form.html"
        filename.write_text(form.html(False))
        case=f.manifest["cases"][0]
        f.manifest["cases"]=[case]
        f.manifest["requirements"]=[{"id":"FORM","states":[{"case":"initial","kind":"screen"}]}]
        f.manifest["form_contracts"]=[{"id":"edit","case":"initial","parent":"FORM",
            "reference_sha256":deployed.digest(filename.read_bytes()),"reference":form.side("Name"),
            "target":form.side("Group name")}]
        scope=f.binding["component_set"]
        paths={"main":("cms","/screen/initial","document"), "style":("static","/form.css","stylesheet"),
               "data":("sis","/form-data","fetch")}
        scope["routes"]={name:{"member":member,"origin":f.servers[member].origin,
                               "path":path,"resource_types":[kind]} for name,(member,path,kind) in paths.items()}
        scope["required_routes"]={"initial":list(paths)}
        f.checker["argv"][-2]=str(Path(gargli.__file__).resolve().parent.parent)
        (f.root/"manifest.json").write_text(json.dumps(f.manifest))
        (f.root/"gargli.json").write_text(json.dumps(f.conf))
        mcp=ToolSession(f.root/"gargli.json")
        reg=mcp.call("gargli_register",{"checklist":{"request":"Implement the application",
                     "include":["Application"],"exclude":[],"items":[]}})
        self.assertEqual(reg["items"],1)
        result=mcp.call("gargli_submit",{"request_id":"deployed-form-"+mode,
                      "snapshot":reg["snapshot"],"contract":reg["contract"]})
        self.assertEqual(result["result"],mcp.call("gargli_status",{"run_id":result["run_id"]})["result"])
        item,=result["result"]["items"]
        state,=item["state_results"]
        return state

    def test_signed_deployment_retains_its_form_behavior_and_pixel_requirements(self):
        for mode, verdict in (("correct","PASS"),("wrong-row","FAIL"),("wrong-before","UNVERIFIED")):
            with self.subTest(mode=mode):
                state=self.exercise(mode)
                self.assertEqual(state["status"],verdict,state)
                if verdict!="UNVERIFIED":
                    self.assertEqual(state["changed_pixels"],0)
