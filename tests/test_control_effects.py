"""Re-score original request bytes, business observations, and the same registered widget."""
from base64 import b64encode
from copy import deepcopy
import hashlib
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
import unittest

from gargli import control_effects as effects, design_reviewed_controls as reviewed, inputs
from test_reviewed_control_packets import ReviewedControlPackets as _Builder


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


EMPTY = digest(b"")
URL = "http://127.0.0.1:8000/reviews/T1/records/S1"
BINDING = {"nonce":"a"*64,"parent_id":"R","case_id":"pending","snapshot":"b"*64}


def press(key, target="self"):
    return {"kind":"press","target":target,"key":key}


def observe(prop,value):
    return {"kind":"observe","selector":"#result","property":prop,"value":value}


def response(method, fields, *, data=b"", **extra):
    return {"kind":"response","method":method,"url":URL,"status":200,
            "request_body_sha256":digest(data),"fields":fields,**extra}


def side(role, steps, initial, disabled=False):
    return {"kind":"workflow","visible_text":"","selector":"#field","position":1,"name":"Label","role":role,
            "workflow":{"initial":initial,"disabled":disabled,"steps":steps}}


def measured(step,index, *, raw=None, initial=""):
    event={"event_id":inputs.digest(["captured",index]),**step}
    if step["kind"] in ("press","type"):
        event["trusted"]=True
    elif step["kind"]=="response":
        event.pop("fields")
        event.pop("sse_event",None)
        event.update(body=b64encode(raw or b"{}").decode(),receipt_sha256=inputs.digest(["transaction",index]))
    elif step["kind"]=="lock":
        event.update(attempted=True,disabled=True,tab_reached=False,before=initial,after=initial,write_count=0)
    return event


class ControlEffects(unittest.TestCase):
    def packet(self,spec,events,side_name="target"):
        effects.validate(spec)
        return {"kind":"workflow", "binding_sha256":effects.stamp(BINDING,side_name,"field",spec),
                "events":events,"initial":spec["workflow"]["initial"]}

    @staticmethod
    def score(spec, proof):
        return effects.verify(BINDING,"target","field",spec,proof)

    def test_checkbox_both_checked_states_and_five_points_each_way(self):
        steps=[observe("text","92"),press("Space"),observe("checked",True),observe("text","97"),
               press("Space"),observe("checked",False),observe("text","92")]
        spec=side("checkbox",steps,False)
        good=self.packet(spec,[measured(s,i) for i,s in enumerate(steps)])
        self.assertEqual([],self.score(spec,good))
        for index,field,wrong in [(1,"trusted",False),(2,"value",False),(3,"value","94"),(6,"value","97")]:
            bad=deepcopy(good)
            bad["events"][index][field]=wrong
            self.assertTrue(self.score(spec,bad))

    def test_memo_requires_fresh_write_and_read_of_the_same_record(self):
        save={"selector":"#save","position":17,"role":"button","name":"Save"}
        fields={"/record":"S1","/memo":"reviewed"}
        write=b'{"memo":"reviewed"}'
        steps=[{"kind":"type","target":"self","text":"reviewed"},press("Tab"),press("Enter",save),
               response("PUT",fields,data=write),response("GET",fields)]
        spec=side("textbox",steps,"")
        raw=b'{"record":"S1","memo":"reviewed"}'
        good=self.packet(spec,[measured(s,i,raw=raw) for i,s in enumerate(steps)])
        self.assertEqual([],self.score(spec,good))
        for i,k,v in [(2,"target","self"),(3,"request_body_sha256",EMPTY),
                      (4,"url",URL+"-other"),(4,"body",b64encode(b'{"record":"S2","memo":"reviewed"}').decode()),
                      (4,"body",b64encode(b'{"record":"S1","memo":"old"}').decode())]:
            bad=deepcopy(good)
            bad["events"][i][k]=v
            self.assertTrue(self.score(spec,bad))
        for attempted in ("missing","reused","stale"):
            bad=deepcopy(good)
            if attempted=="missing":
                bad["events"].pop()
            elif attempted=="reused":
                bad["events"][-1]["receipt_sha256"]=bad["events"][-2]["receipt_sha256"]
            else:
                bad["binding_sha256"]=effects.stamp({**BINDING,"nonce":"c"*64},"target","field",spec)
            with self.assertRaises(ValueError):
                self.score(spec,bad)

    def test_disabled_completion_observes_no_keyboard_reach_no_write_unchanged_memo(self):
        steps=[{"kind":"lock"},response("GET",{"/memo":"saved","/locked":True})]
        spec=side("textbox",steps,"saved",True)
        good=self.packet(spec,[measured(s,i,raw=b'{"memo":"saved","locked":true}',initial="saved")
                               for i,s in enumerate(steps)])
        self.assertEqual([],self.score(spec,good))
        for field,value in (("attempted",False),("tab_reached",True),("disabled",False),("write_count",1),("after","edited")):
            bad=deepcopy(good);bad["events"][0][field]=value
            self.assertTrue(self.score(spec,bad))

    def test_independent_qualification_job_and_terminal_event(self):
        steps=[press("Enter"),response("POST",{"/applicants":1},data=b'{"id":"S1"}'),
               response("GET",{"/count":1,"/failed":0},sse_event="done")]
        spec=side("button",steps,None)
        raw=b'event: start\ndata: {}\n\nevent: done\ndata: {"count":1,"failed":0}\n\n'
        good=self.packet(spec,[measured(steps[0],0),measured(steps[1],1,raw=b'{"applicants":1}'),
                               measured(steps[2],2,raw=raw)])
        self.assertEqual([],self.score(spec,good))
        bad=deepcopy(good)
        bad["events"][2]["body"]=b64encode(raw.replace(b'"failed":0',b'"failed":1')).decode()
        self.assertTrue(self.score(spec,bad))

    def test_collection_uses_original_response_and_hides_expectations_from_sensor(self):
        spec=side("button",[press("Enter"),response("GET",{"/count":1})],None)
        actual=SimpleNamespace(request=SimpleNamespace(method="GET", post_data_buffer=None),url=URL,status=200,
                               body=lambda:b'{"count":1}')
        def sensor(query):
            if query["kind"]=="initial":
                return None
            if query["kind"]=="press":
                return measured(query,0)
            self.assertEqual(set(query),{"kind","method","url"})
            return effects.response_event(actual,event_id="d"*64,receipt_sha256="e"*64)
        packet=effects.collect({"binding":BINDING,"side":"target","control_id":"field"},spec,sensor)
        self.assertEqual([],self.score(spec,packet))

    def test_effect_sequence_observes_committed_values_from_a_separate_reader(self):
        # No browser or product data: two SQLite connections simulate one captured
        # request and its independent re-read. The sensor receives no expected result.
        from pathlib import Path
        from tempfile import TemporaryDirectory

        save={"selector":"#save","position":2,"role":"button","name":"Save"}
        write=b'{"memo":"edited"}'
        steps=[{"kind":"type","target":"self","text":"edited"},press("Tab"),press("Enter",save),
               response("PUT",{"/saved":True},data=write),response("GET",{"/memo":"edited"})]
        spec=side("textbox",steps,"")
        for commit in (True,False):
            with self.subTest(commit=commit), TemporaryDirectory() as folder:
                db=Path(folder)/"synthetic.db"
                with closing(sqlite3.connect(db)) as conn:
                    conn.execute("CREATE TABLE review (memo TEXT)")
                    conn.execute("INSERT INTO review VALUES ('')")
                    conn.commit()
                current={"index":0,"text":""}
                def sensor(query):
                    if query["kind"]=="initial":
                        return ""
                    index=current["index"]
                    current["index"]+=1
                    if query["kind"]=="type":
                        current["text"]=query["text"]
                    if query["kind"]!="response":
                        return measured(query,index)
                    with closing(sqlite3.connect(db)) as conn:
                        if query["method"]=="PUT":
                            conn.execute("UPDATE review SET memo=?", (current["text"],))
                            if commit:
                                conn.commit()
                            response_body=b'{"saved":true}'
                            request_body=write
                        else:
                            row=conn.execute("SELECT memo FROM review").fetchone()
                            response_body=json.dumps({"memo":row[0]}).encode()
                            request_body=None
                    res=SimpleNamespace(request=SimpleNamespace(method=query["method"],post_data_buffer=request_body),
                                        status=200,url=URL,body=lambda:response_body)
                    return effects.response_event(res,event_id=inputs.digest(["event",index]),
                                                  receipt_sha256=inputs.digest(["response",index]))
                proof=effects.collect({"binding":BINDING,"side":"target","control_id":"field"},spec,sensor)
                self.assertEqual(self.score(spec,proof)==[],commit)

    def test_scoped_checkbox_projection_keeps_native_role_and_checked_state(self):
        steps=[press("Space"),observe("text","97")]
        source=side("checkbox",steps,False);source["name"]="Check"
        target=deepcopy(source);target["name"]="Confirm training"
        frames=[];samples=[]
        for side_name,spec in (("reference",source),("target",target)):
            frame=_Builder.frame(spec["name"]); node=frame.controls[0]
            node.update(role="checkbox",capabilities={"inert":False,"input_kind":"checkbox"})
            node["states"]["checked"]=False
            sample=_Builder.observation(spec["name"])
            sample.update(id="field",ax_role="checkbox",text_sha256=digest(b""),plain_action=False,
                          activation=self.packet(spec,[measured(s,i) for i,s in enumerate(steps)],side_name))
            frames.append(frame);samples.append(sample)
        case={"control_contracts":[{"id":"field","reference":source,"target":target}]}
        changed,rows=reviewed.compare(case,*frames,[samples[0]],[samples[1]],binding=BINDING)
        self.assertEqual("PASS",rows[0]["status"])
        self.assertEqual("checkbox",changed.controls[0]["role"])
        for field,wrong in (("role","button"),("name","Wrong"),("checked",True)):
            f=deepcopy(frames[1]);s=deepcopy(samples[1]);s["activation"]=None
            if field=="role":
                f.controls[0]["role"]=wrong;s["ax_role"]=wrong
            elif field=="name":
                f.controls[0]["name"]=wrong;s["ax_name_sha256"]=digest(wrong.encode())
            else:
                f.controls[0]["states"]["checked"]=wrong
            _,result=reviewed.compare(case,frames[0],f,[samples[0]],[s],binding=BINDING)
            self.assertEqual("FAIL",result[0]["status"])

    def test_roles_keys_and_readback_paths_are_frozen(self):
        for spec in (side("link",[press("Enter"),observe("text","ok")],None),
                     side("checkbox",[press("Enter"),observe("text","ok")],False),
                     side("textbox",[{"kind":"type","target":"self","text":"x"}],""),
                     side("textbox",[{"kind":"lock"},press("Enter")],"",True),
                     side("button",[press("Space"),dict(response("GET",{}),url="file:///tmp/key")],None)):
            with self.assertRaises(ValueError):
                effects.validate(spec)
