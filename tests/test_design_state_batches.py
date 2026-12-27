"""A single reservation/run with individually bounded and independently bound visual batches."""
import importlib.util
import json
import unittest

from gargli.history import HistoryError
from gargli.mcp_tools import ToolSession

from gargli import design_batches, design_states, inputs, preflight
import test_gargli_state_service as local
import test_deployed_state_flow as remote


def _fixture(test, cls):
    fixture = cls()
    fixture.setUp()
    test.addCleanup(fixture.doCleanups)
    return fixture


class BatchPlan(unittest.TestCase):
    def test_full_101_state_inventory_expands_to_exactly_the_requested_14_parents(self):
        groups = [{"id":f"p{i}","states":[{"case":f"s{i}-{j}","kind":"screen"}
                      for j in range(8 if i < 3 else 7)]} for i in range(14)]
        cases = [{"id":s["case"]} for g in groups for s in g["states"]]
        raw = [{"id":"part-"+g["id"],"parents":[g["id"]],"timeout_seconds":90} for g in groups]
        plan = design_batches.compile_plan(raw,groups,cases,300)
        self.assertEqual(sum(len(x["cases"]) for x in plan),101)
        self.assertEqual(design_batches.reservation(plan,{"timeout_seconds":300}), (14,1260))
        self.assertEqual(design_batches.reservation(plan,{"timeout_seconds":300,
                "service_binding":{"probe_timeout_seconds":5}}), (42,1400))
        self.assertEqual(design_batches.reservation(None,{"timeout_seconds":300}), (1,300))

    def test_overlay_whole_surface_travels_with_its_owned_state(self):
        groups = [{"id":"body","states":[{"case":"base","kind":"screen"},{"case":"dialog","kind":"screen"},
                          {"case":"surface-abc","kind":"screen","surface_for":"dialog"}]}]
        cases = [{"id":s["case"]} for s in groups[0]["states"]]
        good = [{"id":"one","cases":["base"]},{"id":"two","cases":["dialog"]}]
        self.assertEqual(design_batches.compile_plan(good,groups,cases,30)[1]["cases"],["dialog","surface-abc"])
        for bad in ([*good,{"id":"three","cases":["surface-abc"]}], [good[0]],
                    [dict(good[0],timeout_seconds=31),good[1]], [*good,good[0]],
                    [good[0],dict(good[1],parents=["body"])], [dict(good[0],cases=["base","base"])]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                design_batches.compile_plan(bad,groups,cases,30)
        with self.assertRaisesRegex(ValueError,"explicit owner"):
            design_batches.compile_plan(good,groups,[*cases,{"id":"extra"}],30)

    def test_runtime_flags_unknown_or_replayed_capture_across_batches(self):
        f = _fixture(self, local.RequiredStateService)
        f.manifest["state_batches"] = [{"id":"one","cases":["initial"]},{"id":"two","cases":["details"]}]
        (f.root / "reference/manifest.json").write_text(json.dumps(f.manifest))
        f.register("complete")
        service = f.session._service(readonly=True)
        head,frozen = service.history.contract(service.task)
        target = service.snapshot()["snapshot"]
        counters = []
        def invoked(spec, owners, root, *, state_invocation):
            request = json.loads(state_invocation[0].read_bytes())
            job = request["batch"]
            counters.append((job["ordinal"], request["nonce"], job["run_id"], job["plan_sha256"]))
            state, = request["requirements"][0]["states"]
            self.assertEqual([c["id"] for c in request["cases"]], [state["case"]])
            verifier = state_invocation[1]
            verifier.transactions = {"receipt:"+ "f"*64: {("screen",state["case"],"current")}}
            if job["ordinal"] == 1:
                self.binding = design_states._binding(request,"screen",state["case"])
            else:
                self.assertNotEqual(self.binding["batch"], design_states._binding(request,"screen",state["case"])["batch"])
            return {"receipt":{"reason":"EXITED","outcome_unknown":False}, "cases":{
                    "screen":{"status":"PASS","state_results":[dict(state,status="PASS",code="DESIGN_MATCH")]}}}
        result = design_batches.execute(f.root,service.config,frozen,service.specs["reviewed"],target,head,
                                        "a"*32,lambda:None,invoked,{})
        self.assertEqual([s["code"] for s in result["cases"]["screen"]["state_results"]],["STATE_RESPONSE_REPLAY"]*2)
        self.assertEqual([row[0] for row in counters],[1,2])
        self.assertNotEqual(counters[0][1],counters[1][1])
        self.assertEqual(counters[0][2:],counters[1][2:])

    def test_failed_timeout_or_snapshot_change_stops_other_batches_and_preserves_known_diff(self):
        f = _fixture(self, local.RequiredStateService)
        f.manifest["state_batches"] = [{"id":"one","cases":["initial"]},{"id":"two","cases":["details"]}]
        (f.root / "reference/manifest.json").write_text(json.dumps(f.manifest))
        f.register("complete")
        service = f.session._service(readonly=True)
        head,frozen = service.history.contract(service.task)
        snapshot = service.snapshot()["snapshot"]
        for mode in ("TARGET_CHANGED","TIMEOUT","OUTCOME_UNKNOWN"):
            calls = []
            def checker(spec, parents, root, *, state_invocation):
                calls.append(1)
                actual = "EXITED" if mode == "TARGET_CHANGED" else mode
                observed = [{"case":"initial","kind":"screen","status":"FAIL","code":"DESIGN_MISMATCH"}] if actual=="EXITED" else []
                return {"receipt":{"reason":actual,"outcome_unknown":actual=="OUTCOME_UNKNOWN"},
                        "cases":{"screen":{"status":"FAIL" if observed else "UNVERIFIED","state_results":observed}}}
            guard = lambda: mode if calls and mode == "TARGET_CHANGED" else None
            result = design_batches.execute(f.root,service.config,frozen,service.specs["reviewed"],snapshot,head,
                                            "a"*32,guard,checker,{})
            self.assertEqual(len(calls),1)
            self.assertEqual(result["receipt"]["reason"],mode)
            parent = result["cases"]["screen"]
            self.assertEqual(parent["status"],"UNVERIFIED")
            self.assertEqual(parent["state_results"][1]["code"],mode)
            if mode=="TARGET_CHANGED":
                self.assertEqual(parent["state_results"][0]["status"],"FAIL")

    @unittest.skipUnless(importlib.util.find_spec("playwright"),"install the design extra")
    def test_local_chromium_one_mcp_run_with_two_state_calls_and_one_feature(self):
        f = _fixture(self, local.RequiredStateService)
        f.manifest["state_batches"]=[{"id":"closed","cases":["initial"],"timeout_seconds":90},
                                     {"id":"open","cases":["details"],"timeout_seconds":100}]
        (f.root / "reference/manifest.json").write_text(json.dumps(f.manifest))
        registered = f.register("complete")
        service = f.session._service(readonly=True)
        ready = preflight.inspect_readiness(f.path, f.session.state)
        self.assertEqual(ready["budget"]["calls"]["required"],3)
        self.assertEqual(ready["budget"]["seconds"]["required"],310)
        run, row = f.submit(registered,"one-request")
        self.assertEqual(row["status"],"PASS")
        self.assertEqual(len(row["state_results"]),2)
        receipt = run["result"]["receipts"]["reviewed"]
        self.assertEqual([sub["run_id"] for sub in receipt["batches"]],[run["run_id"]]*2)
        self.assertEqual(run["result"]["verdict"],"PASSED")
        self.assertEqual(service.history.time_budget(service.task)["used_seconds"],310)

    @unittest.skipUnless(importlib.util.find_spec("playwright"),"install the design extra")
    def test_real_three_services_two_probe_pairs_and_one_submission(self):
        f = _fixture(self, remote.DeployedRequiredStates)
        # The fixture omits the print state for this role. The second parent
        # is split across batches and is still reported exactly once.
        f.manifest['state_batches']=[{"id":"before","cases":["initial","independent"],"timeout_seconds":100},
                                     {"id":"after","cases":["key-state"],"timeout_seconds":100}]
        run,rows,_ = f.run_qa("complete")
        self.assertEqual(run["result"]["verdict"],"PASSED",rows)
        receipt = run["result"]["receipts"]["live"]
        self.assertEqual(len(receipt["batches"]),2)
        self.assertEqual(len(rows),2)
        for sub in receipt["batches"]:
            self.assertEqual(sub["run_id"],run["run_id"])
            audit = sub["service_binding"]
            self.assertEqual((audit["before"]["reason"],audit["after"]["reason"]),("VERIFIED","VERIFIED"))

    def synthetic(self, timeout, *, mode="complete"):
        # Real independent child processes; the tiny registered PNG/box pair
        # isolates dispatch and aggregation from the genuine Chromium tests above.
        f = _fixture(self,local.RequiredStateService)
        template = f.manifest["cases"][0]
        groups = [{"id":f"view{i}","states":[{"case":f"c{i}-{n}","kind":"screen"}
                  for n in range(8 if i<3 else 7)]} for i in range(14)]
        f.manifest["cases"] = [{**template,"id":s["case"],"state":s["case"]} for g in groups for s in g["states"]]
        f.manifest["requirements"] = groups
        f.manifest["state_batches"] = [{"id":"part-"+g["id"],"parents":[g["id"]],"timeout_seconds":timeout} for g in groups]
        (f.root/"reference/manifest.json").write_text(json.dumps(f.manifest))
        driver = f.root/"checks/driver.py"
        driver.write_text(FAKE_COLLECTOR)
        f.config["checkers"]["reviewed"]["timeout_seconds"] = 300
        f.config["checkers"]["reviewed"]["argv"][-1] = mode
        f.path.write_text(json.dumps(f.config))
        session = ToolSession(f.path)
        reg = session.call("gargli_register",{"checklist":{**f.checklist,"items":[]}})
        args = {"request_id":"one-official-request","contract":reg["contract"],"snapshot":reg["snapshot"]}
        return f,session,args

    def test_real_101_packets_collect_14_rows_and_idempotent_single_sqlite_run(self):
        f,session,args = self.synthetic(10)
        before = preflight.inspect_readiness(f.path,session.state)["budget"]
        self.assertEqual((before["calls"]["required"],before["seconds"]["required"]),(14,140))
        run = session.call("gargli_submit",args)
        self.assertEqual(run["result"]["verdict"],"PASSED")
        rows = run["result"]["items"]
        self.assertEqual((len(rows),sum(len(r["state_results"]) for r in rows)),(14,101))
        replay = session.call("gargli_submit",args)
        self.assertEqual(replay["run_id"],run["run_id"])
        evidence = [json.loads(line) for line in (f.root/"observed.jsonl").read_text().splitlines()]
        self.assertEqual(len({row["nonce"] for row in evidence}),14)
        self.assertEqual(len(evidence),14)
        self.assertEqual({r["batch"]["run_id"] for r in evidence},{run["run_id"]})
        self.assertEqual(session._service(readonly=True).history.time_budget("state-gate")["used_seconds"],140)

    def test_short_preflight_refuses_submission_before_creating_run(self):
        f,session,args = self.synthetic(300)
        ready = preflight.inspect_readiness(f.path,session.state)
        self.assertIn("TIME_BUDGET",ready["issues"])
        self.assertEqual(ready["budget"]["seconds"]["required"],4200)
        self.assertEqual(ready["budget"]["seconds"]["shortfall"],600)
        with self.assertRaises(HistoryError) as rejected:
            session.call("gargli_submit",args)
        self.assertEqual(rejected.exception.code,"TIME_BUDGET")
        self.assertFalse((f.root/"observed.jsonl").exists())
        self.assertEqual(session._service(readonly=True).history.time_budget("state-gate")["used_seconds"],0)

    def test_real_child_timeout_is_not_retried_or_charged_only_one_call(self):
        f,session,args = self.synthetic(1,mode="timeout")
        run = session.call("gargli_submit",args)
        receipt = run["result"]["receipts"]["reviewed"]
        self.assertEqual((receipt["reason"],len(receipt["batches"])),("TIMEOUT",1))
        self.assertNotEqual(run["result"]["verdict"],"PASSED")
        self.assertEqual(len((f.root/"observed.jsonl").read_text().splitlines()),1)
        self.assertEqual(session._service(readonly=True).history.time_budget("state-gate")["used_seconds"],14)


FAKE_COLLECTOR = """
import json,os,sys,time
from pathlib import Path
sys.path[:0] = [sys.argv[1],str(Path(sys.argv[1]) / 'tests')]
from gargli import design_states as protocol
from test_gargli_design_states import RequiredStates
req = json.loads(Path(os.environ['GARGLI_DESIGN_STATE_REQUEST']).read_bytes())
with Path('observed.jsonl').open('a') as out:
    print(json.dumps({'nonce':req['nonce'],'batch':req['batch']}),file=out,flush=True)
if sys.argv[2]=='timeout':
    time.sleep(6)
rows = []
for group in req['requirements']:
    proofs = []
    for state in group['states']:
        case, = [c for c in req['cases'] if c['id']==state['case']]
        observed = [protocol._envelope(req,group['id'],state['case'],side,req['entries'][case[side]],
                    {'frame':RequiredStates.frame(None)}) for side in ('reference','target')]
        proofs.append(protocol.record_state(req,group['id'],state['case'],reference=observed[0],current=observed[1]))
    rows.append({'id':group['id'],'status':'OBSERVED','states':proofs})
print(json.dumps({'cases':rows}))
"""
