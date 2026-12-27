"""Real two-origin Chromium actions across two independently signed synthetic sessions."""
from copy import deepcopy
from hashlib import sha256
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import secrets
from threading import Thread
import unittest
from urllib.parse import parse_qs, urlsplit

from gargli import business_evidence, business_workflow as wf, design_components
from gargli.design_state_service import request_fingerprint


def sha(value):
    return sha256(value.encode()).hexdigest()


def roster_document(origin):
    return """<!doctype html><label>Notice<select><option>spring</option><option>winter</option></select></label>
    <label>Page<input type=number min=1 value=1></label><button>Load</button><output></output><ol></ol>
    <script>
    const pages = new Map();
    document.querySelector('button').onclick = async () => {
      const notice = document.querySelector('select').value, index = Number(document.querySelector('input').value);
      const query = new URLSearchParams({notice, page:index});
      const response = await fetch(ORIGIN+'/value?'+query, {credentials:'include'});
      const data = await response.json();
      const output = document.querySelector('output'), list = document.querySelector('ol');
      if (output.dataset.notice !== notice) pages.clear();
      pages.set(index,data.rows);
      list.replaceChildren(...data.rows.map(id => {
        const row = document.createElement('li'); row.textContent = id; return row;
      }));
      output.textContent = data.count;
      output.dataset.notice = notice;
      output.dataset.seq = String(Number(output.dataset.seq||0)+1);
    };
    </script>""".replace("ORIGIN",json.dumps(origin))


class Server(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", self.server.cms)
        self.send_header("Access-Control-Allow-Credentials", "true")
        self.send_header("Access-Control-Allow-Headers", "X-Stage")
        self.end_headers()

    def do_GET(self):
        self.reply()

    def do_POST(self):
        body=self.rfile.read(int(self.headers["Content-Length"])).decode()
        self.server.writes.append(body)
        self.server.number = 2 if body=="restore" or self.server.mode=="defect" else 5
        self.reply()

    def reply(self):
        server=self.server
        key=self.headers.get("Cookie","")
        role,region,session=server.accounts[key]
        if server.mode.startswith("roster") and self.path=="/app":
            body=roster_document(server.sis).encode()
            mime="text/html"
        elif server.mode.startswith("roster"):
            params=parse_qs(urlsplit(self.path).query,strict_parsing=True)
            notice,number=params["notice"][0],int(params["page"][0])
            count=0 if region=="south" else {"spring":33,"winter":470}[notice]
            first=(number-1)*15
            ids=[f"{notice}-{index:04d}" for index in range(first+1,min(first+15,count)+1)]
            if server.mode=="roster-defect" and notice=="winter" and number==17:
                ids[10],ids[11]=ids[11],ids[10]
            body=json.dumps({"count":count,"rows":ids}).encode()
            mime="application/json"
        elif self.path=="/app":
            script="""
              const base = BASE;
              async function read() {
                const res=await fetch(base+'/value',{credentials:'include'});
                const out=document.querySelector('output');
                out.textContent=await res.text();
                out.dataset.seq=String(1+Number(out.dataset.seq||0));
              }
              for (const el of document.querySelectorAll('button')) el.onclick = async ()=>{
                if(el.id!=='read'){const ack=await fetch(base+'/set',{method:'POST',body:el.id,credentials:'include'});await ack.text();}
                await read();
              };
              read();""".replace("BASE",json.dumps(server.sis))
            body=("<main><button id=read>Read</button><button id=adjust>Adjust</button>"
                  "<button id=restore>Restore</button><output></output></main><script>"+script+"</script>").encode()
            mime="text/html"
        else:
            body=str(server.number if role=="field" else 7).encode()
            mime="text/plain"
        seq=len(server.events)
        challenge=self.headers.get("X-Stage")
        server.events.append((self.command,self.path,session,challenge))
        if server.mode=="wrong-role" and self.path=="/value":
            role="foreign"
        if server.mode=="rotated" and self.path=="/value" and server.writes:
            session="replacement"+session
        receipt={"service_identity":server.identity,"body_sha256":sha256(body).hexdigest(),"counter":seq,
                 "challenge":challenge,"actor_sha256":wf.actor_fingerprint(role,region),
                 "session_sha256":sha("fixture issuer:"+session),"url":self.path,"method":self.command}
        content=json.dumps(receipt,sort_keys=True)
        self.send_response(200)
        for name,value in {"Access-Control-Allow-Origin":server.cms,"Access-Control-Allow-Credentials":"true",
                           "Content-Type":mime,"Cache-Control":"no-store","Content-Length":str(len(body)),
                           "X-Receipt":content,"X-Signature":hmac.digest(server.key,content.encode(),"sha256").hex()}.items():
            self.send_header(name,value)
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(importlib.util.find_spec("playwright"),"Chromium extra required")
class WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        driver=sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser=driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.servers={name:ThreadingHTTPServer(("127.0.0.1",0),Server) for name in ("cms","sis")}
        self.origins={k:f"http://127.0.0.1:{s.server_port}" for k,s in self.servers.items()}
        self.accounts={label:secrets.token_hex(16) for label in ("field","city","second-office")}
        for name,server in self.servers.items():
            server.identity={"service":name,"environment":"dev","deployment":sha(name+"artifact"),"snapshot":sha(name+"source")}
            server.cms,server.sis=self.origins["cms"],self.origins["sis"]
            server.accounts={"qa="+v:(("field","south",v) if k=="second-office" else (k,"north",v))
                             for k,v in self.accounts.items()}
            server.key=secrets.token_bytes(32)
            server.number=2;server.mode="normal";server.events=[];server.writes=[]
            thread=Thread(target=server.serve_forever,kwargs={"poll_interval":0.01},daemon=True)
            thread.start()
            self.addCleanup(server.server_close);self.addCleanup(thread.join);self.addCleanup(server.shutdown)
        routes={k:{"origin":self.origins[name],"path":path,"resource_types":[kind],"member":name}
                for k,name,path,kind in (("page","cms","/app","document"),("get","sis","/value","fetch"),
                                        ("set","sis","/set","fetch"))}
        fps={k:[request_fingerprint("GET" if k!="set" else "POST",v["origin"]+v["path"],body)
                  for body in ((b"adjust",b"restore") if k=="set" else (b"",))] for k,v in routes.items()}
        steps=[]
        for sid,label,material in (("initial","field",{"page":fps["page"],"get":fps["get"]}),
                                   ("adjust","field",{"set":fps["set"][:1],"get":fps["get"]}),
                                   ("restore","field",{"set":fps["set"][1:],"get":fps["get"]}),
                                   ("cross","city",{"page":fps["page"],"get":fps["get"]})):
            steps.append({"id":sid,"session":label,"actor_sha256":wf.actor_fingerprint(label,"north"),
                          "identity_route":"get","requests":material,"fields":["number"],
                          "expected":{"number":wf.value_fingerprint(2)} if sid=="initial" else {}})
        relations=[{"left":["initial","number"],"op":op,"right":[j,"number"]}
                   for op,j in (("different","adjust"),("same","restore"),("different","cross"))]
        self.definition={"purpose":wf.PURPOSE,"members":{k:s.identity for k,s in self.servers.items()},"routes":routes,
                         "required_routes":{"edit":list(routes)},"required_requests":{"edit":fps},
                         "target_snapshot":self.servers["cms"].identity["snapshot"],
                         "workflows":{"edit":{"steps":steps,"comparisons":relations}}}
        wf.validate(self.definition)
        self.binding={"component_set":self.definition,"environment":"dev","probe_timeout_seconds":5}
        expected=design_components.expected(self.binding,self.definition["target_snapshot"])
        phase=design_components.observe(expected,self.definition["members"])
        self.audit={"expected":expected,"before":phase,"after":phase}

    def context(self,label):
        ctx=self.browser.new_context(service_workers="block")
        ctx.add_cookies([{"name":"qa","value":self.accounts[label],"domain":"127.0.0.1","path":"/","httpOnly":True}])
        return ctx

    def perform(self,page,sid,challenge):
        page.context.set_extra_http_headers({"X-Stage":challenge})
        if sid in ("initial","cross"):
            page.goto(self.origins["cms"]+"/app")
            page.locator("output:not(:empty)").wait_for()
        else:
            old=page.locator("output").get_attribute("data-seq")
            page.locator("#"+sid).click()
            page.wait_for_function("v=>document.querySelector('output').dataset.seq!==v",arg=old)

    def observe(self,page,sid):
        return {"number":int(page.locator("output").inner_text())}

    def verify(self,response,challenge):
        receipt=response.headers["x-receipt"]
        name="cms" if response.url.startswith(self.origins["cms"]) else "sis"
        expected=hmac.digest(self.servers[name].key,receipt.encode(),"sha256").hex()
        if not hmac.compare_digest(expected,response.headers["x-signature"]):
            raise ValueError("Bad issuer")
        data=json.loads(receipt)
        if data["url"]!=response.url.removeprefix(self.origins[name]) or data["method"]!=response.request.method:
            raise ValueError("Wrong transaction")
        result={k:data[k] for k in ("service_identity","challenge","body_sha256")}
        result["receipt_sha256"]=sha(receipt)
        if urlsplit(response.url).path=="/value":
            result.update(actor_sha256=data["actor_sha256"],session_sha256=data["session_sha256"])
        return result

    def collect(self,batch,perform=None):
        batch.select(self.audit["before"])
        return wf.capture(batch.request,"edit",new_context=self.context,perform=perform or self.perform,
                          observe=self.observe,verify_response=self.verify)

    def batch(self):
        return business_evidence.invocation(self.binding,self.definition["target_snapshot"],sha("contract"),"a"*32,["edit"])

    def test_two_roles_and_repeated_get_verify_order_change_restore_and_identity(self):
        for mode,verdict in (("normal","PASS"),("defect","FAIL")):
            with self.subTest(mode=mode), self.batch() as batch:
                sis=self.servers["sis"];sis.mode=mode;sis.events=[];sis.writes=[]
                row=self.collect(batch)
                result=batch.score({"cases":[row]},self.audit)["edit"]
                self.assertEqual(result["status"],verdict,result)
                self.assertEqual(result["workflow"]["steps"],["initial","adjust","restore","cross"])
                reads=[e for e in sis.events if e[1]=="/value"]
                self.assertEqual(len(reads),4)
                self.assertEqual(len({e[3] for e in reads}),4)
                self.assertEqual(len({e[2] for e in reads}),2)
                self.assertEqual(sis.writes,["adjust","restore"])
                if verdict=="FAIL":
                    self.assertEqual(result["workflow"]["failed"],[self.definition["workflows"]["edit"]["comparisons"][0]])
                self.assertTrue(all(secret not in repr(result) for secret in self.accounts.values()))

    def test_wrong_or_rotated_session_never_certifies_case(self):
        for mode in ("wrong-role","rotated"):
            self.servers["sis"].mode=mode
            with self.subTest(mode=mode),self.batch() as batch:
                with self.assertRaises(ValueError):
                    self.collect(batch)
                self.assertEqual(list(batch.packets.iterdir()),[])
                if mode=="wrong-role":
                    self.assertEqual(self.servers["sis"].writes,[])

    def test_duplicate_get_inside_step_has_only_one_server_delivery(self):
        def replay(page,sid,challenge):
            self.perform(page,sid,challenge)
            if sid=="initial":
                page.evaluate("url=>fetch(url,{credentials:'include'}).catch(()=>null)",self.origins["sis"]+"/value")
        with self.batch() as batch:
            with self.assertRaises(ValueError):
                self.collect(batch,replay)
        self.assertEqual(sum(e[1]=="/value" for e in self.servers["sis"].events),1)
        self.assertEqual(self.servers["sis"].writes,[])

    def test_swapped_stale_or_replayed_stage_cannot_pass_packet_rescore(self):
        with self.batch() as batch:
            row=self.collect(batch)
            file=next(batch.packets.iterdir())
            original=json.loads(file.read_bytes())
            for mutation in ("swapped","stale","duplicate","session"):
                packet=deepcopy(original)
                stages=packet["stages"]
                if mutation=="swapped": stages[1],stages[2]=stages[2],stages[1]
                if mutation=="stale": stages[1]["challenge"]=stages[0]["challenge"]
                if mutation=="duplicate": stages[1]["responses"][-1]["receipt_sha256"]=stages[0]["responses"][-1]["receipt_sha256"]
                if mutation=="session":
                    stages[-1]["responses"][-1]["session_sha256"]=stages[0]["responses"][-1]["session_sha256"]
                file.write_text(json.dumps(packet))
                forged={**row,"packet_sha256":sha256(file.read_bytes()).hexdigest()}
                out=batch.score({"cases":[forged]},self.audit)["edit"]
                self.assertEqual(out["status"],"UNVERIFIED",(mutation,out))

    def test_full_roster_pages_across_offices_and_notices(self):
        definition=self.definition
        sequence=[("empty", "second-office", "spring", 0, 1)]
        for notice,count in (("spring",33),("winter",470)):
            sequence.extend((f"{notice}{p}","field",notice,count,p) for p in range(1,(count+14)//15+1))
        sequence.append(("reread","field","winter",470,32))
        definition["routes"].pop("set")
        fingerprints=definition["required_requests"]["edit"]
        fingerprints.pop("set")
        fingerprints["get"]=[]
        definition["required_routes"]["edit"]=["page","get"]
        steps=[]
        roster_expected={}
        for i,(sid,session,notice,count,page_num) in enumerate(sequence):
            url=self.origins["sis"]+f"/value?notice={notice}&page={page_num}"
            fp=request_fingerprint("GET",url,b"")
            if fp not in fingerprints["get"]:
                fingerprints["get"].append(fp)
            requests={"get":[fp]}
            if not i or session!=sequence[i-1][1]:
                requests["page"]=fingerprints["page"]
            expected_ids=[f"{notice}-{n:04d}" for n in range(1,count+1)]
            selected=expected_ids[15*(page_num-1):15*page_num]
            expected={"count":wf.value_fingerprint(count),"page_ids":wf.value_fingerprint(selected)}
            if sid in ("empty","spring3","winter32","reread"):
                expected["ordered_ids"]=wf.value_fingerprint(expected_ids)
                roster_expected[sid]=expected_ids
            steps.append({"id":sid,"session":session,"actor_sha256":wf.actor_fingerprint(
                "field","south" if session=="second-office" else "north"),"identity_route":"get",
                "requests":requests,"fields":list(expected),"expected":expected})
        definition["workflows"]["edit"]={"steps":steps,"comparisons":[
            {"left":["winter32","ordered_ids"],"op":"same","right":["reread","ordered_ids"]},
            {"left":["empty","ordered_ids"],"op":"different","right":["spring3","ordered_ids"]}]}
        wf.validate(definition)
        expected=design_components.expected(self.binding,definition["target_snapshot"])
        phase=design_components.observe(expected,definition["members"])
        self.audit={"expected":expected,"before":phase,"after":phase}
        plan={s[0]:s for s in sequence}
        def perform(page,sid,challenge):
            page.context.set_extra_http_headers({"X-Stage":challenge})
            if sid in ("empty","spring1"):
                page.goto(self.origins["cms"]+"/app")
            _,_,notice,_,page_num=plan[sid]
            page.get_by_label("Notice").select_option(notice)
            page.get_by_label("Page").fill(str(page_num))
            old=page.locator("output").get_attribute("data-seq")
            page.get_by_role("button",name="Load").click()
            page.wait_for_function("v=>Number(document.querySelector('output').dataset.seq||0)>Number(v||0)",arg=old)
        def observe(page,sid):
            result={"count":int(page.locator("output").inner_text()),"page_ids":page.locator("ol li").all_text_contents()}
            if sid in roster_expected:
                result["ordered_ids"]=page.evaluate("()=>[...pages].sort(([a],[b])=>a-b).flatMap(([,ids])=>ids)")
            return result
        for mode,status in (("roster","PASS"),("roster-defect","FAIL")):
            for service in self.servers.values():
                service.mode=mode
                service.events=[]
            with self.subTest(mode=mode),self.batch() as batch:
                batch.select(self.audit["before"])
                row=wf.capture(batch.request,"edit",new_context=self.context,perform=perform,
                               observe=observe,verify_response=self.verify)
                result=batch.score({"cases":[row]},self.audit)["edit"]
                self.assertEqual(result["status"],status,result)
                actual=self.servers["sis"].events
                self.assertEqual(len(actual),37)
                self.assertEqual(len({e[3] for e in actual}),37)
                self.assertEqual(len({e[2] for e in actual}),2)
                self.assertEqual([e[1] for e in actual],[
                    f"/value?notice={notice}&page={page_num}" for _,_,notice,_,page_num in sequence])
                if status=="FAIL":
                    self.assertEqual(result["workflow"]["failed"],[
                        {"step":"winter17","field":"page_ids"},{"step":"winter32","field":"ordered_ids"},
                        {"step":"reread","field":"ordered_ids"}])

    def test_operator_contract_rejects_unverifiable_and_unbounded_observations(self):
        for error in ("actor-change","absent-expectation","unexamined-field","duplicated-request",
                      "too-many-steps","unknown-relation","tautology","wrong-source"):
            candidate=deepcopy(self.definition)
            plan=candidate["workflows"]["edit"]
            steps=plan["steps"]
            if error=="actor-change":
                steps[1]["actor_sha256"]=wf.actor_fingerprint("field","south")
            elif error=="absent-expectation":
                steps[0]["expected"]={}
            elif error=="unexamined-field":
                steps[1]["fields"].append("other")
            elif error=="duplicated-request":
                steps[1]["requests"]["set"]*=2
            elif error=="too-many-steps":
                steps.extend(dict(steps[0],id=str(n)) for n in range(61))
            elif error=="unknown-relation":
                plan["comparisons"][0]["left"]=["absent","number"]
            elif error=="tautology":
                plan["comparisons"][0]["left"]=plan["comparisons"][0]["right"]
            elif error=="wrong-source":
                candidate["target_snapshot"]=sha("other-source")
            with self.subTest(error=error),self.assertRaises(ValueError):
                wf.validate(candidate)

    def test_observed_collections_preserve_order_and_reject_overflow(self):
        at_limit=list(range(1024))
        self.assertNotEqual(wf.value_fingerprint(at_limit),wf.value_fingerprint(at_limit[::-1]))
        with self.assertRaises(ValueError):
            wf.value_fingerprint(at_limit+[1024])
        with self.assertRaises(ValueError):
            wf.value_fingerprint({"invalid":float("nan")})
