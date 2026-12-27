"""Measure operator-reviewed form controls and their real input effects in Chromium."""
import json
import secrets
import time

from dataclasses import replace

from . import control_forms, design_controls
from .design_reviewed_controls import _unchanged_document


# This realm is isolated from page script. Keep DOM object identity across each
# focus/activation so a selector cannot redirect a real input to a replacement.
_SCENE = r"""(o => {
  const visible = n => n.getClientRects().length && n.checkVisibility({checkVisibilityCSS:true,checkOpacity:true});
  const excluded = n => o.excluded.some(s=>n.closest(s));
  const find = s => [...document.querySelectorAll(s)].filter(visible);
  const one = s => {const ns=find(s);if(ns.length!==1) throw Error('ambiguous form locator');return ns[0];};
  const root=one(o.region), nodes=o.controls.map(c=>one(c.selector));
  if(new Set(nodes).size!==nodes.length || nodes.some(n=>!root.contains(n)||excluded(n)||!n.matches(o.widgets)))
    throw Error('unowned or repeated form control');
  const bounded=v=>{if(typeof v==='string' && v.length>8192)throw Error('unbounded form observation');return v;};
  const live=i=>{const n=nodes[i];if(!n.isConnected||!root.contains(n)||excluded(n)||one(o.controls[i].selector)!==n)
    throw Error('form control was replaced');return n;};
  const inputValue=n=>{
    if(n instanceof HTMLInputElement && ['password','file','hidden'].includes(n.type))
      throw Error('protected form input');
    return n instanceof HTMLInputElement || n instanceof HTMLTextAreaElement ||
      n instanceof HTMLSelectElement ? bounded(n.value) : null;
  };
  const active=()=>nodes.indexOf(document.activeElement);
  const states=new Set();
  let disarm=()=>{}, events;
  return {
    node(i){return live(i);},
    describe(i){
      const node=live(i), widgets=[...root.querySelectorAll(o.widgets)].filter(visible);
      if(root.matches(o.widgets))widgets.unshift(root);
      const parent=node.parentElement?.closest(o.widgets);
      let parentID=null;
      if(parent && root.contains(parent)){
        const p=nodes.indexOf(parent);
        if(p<0)throw Error('form widget parent is not registered');
        parentID=o.controls[p].id;
      }
      const r=node.getBoundingClientRect(), b=root.getBoundingClientRect();
      const pressed=node.getAttribute('aria-pressed');
      const desc={position:widgets.indexOf(node)+1,visible_text:bounded(node.innerText),
        placeholder:bounded(node.getAttribute('placeholder')),
        value:inputValue(node),
        disabled:node.matches(':disabled,[aria-disabled=true i]')||Boolean(node.closest('[inert]')),
        pressed:pressed===null?null:pressed==='true'?true:pressed==='false'?false:pressed,
        parent:parentID,bounds:[r.x-b.x,r.y-b.y,r.width,r.height]};
      if('sibling' in o.controls[i]){
        const sib=o.controls.findIndex(c=>c.id===o.controls[i].sibling);
        desc.sibling=node.parentElement===live(sib).parentElement?o.controls[sib].id:null;
      }
      return desc;
    },
    restart(){states.clear();},
    visit(){
      const n=document.activeElement, seen=states.has(n);states.add(n);
      return {index:active(),seen,boundary:n===document.body||n===document.documentElement};
    },
    focused(i){return document.activeElement===live(i);},
    outcome(f){
      // An approved effect can reach a retained summary behind a closing modal.
      // Never measure an explicitly excluded host region.
      const ns=find(f.selector);if(ns.some(excluded))throw Error('effect in an excluded region');
      if(ns.length>256)throw Error('unbounded form effect');
      if(f.property==='count')return ns.length;
      if(f.property==='texts')return ns.map(n=>bounded(n.innerText));
      if(ns.length>1)throw Error('ambiguous form effect');
      if(f.property==='visible')return ns.length===1;
      if(!ns.length)throw Error('missing required effect node');
      const n=ns[0];
      if(f.property==='text')return bounded(n.innerText);
      if(f.property==='value' && (n instanceof HTMLInputElement||n instanceof HTMLTextAreaElement||
        n instanceof HTMLSelectElement))return inputValue(n);
      if(f.property==='checked' && n instanceof HTMLInputElement && ['checkbox','radio'].includes(n.type))return n.checked;
      if(f.property==='pressed' && ['false','true'].includes(n.getAttribute('aria-pressed')))
        return n.getAttribute('aria-pressed')==='true';
      throw Error('unsupported effect on selected node');
    },
    arm(i,action,key){
      const n=live(i); disarm(); events=[];
      const type={press:'keydown',click:'click',fill:'input'}[action];
      const listen=e=>{
        if(!e.isTrusted || (action==='click' && (e.button!==0||e.detail<1)))return;
        const at=n===e.target.closest(o.widgets), focused=document.activeElement===n;
        if(events.length<514)events.push({at,focused,key:action==='press'?e.key:null,
          data:action==='fill'&&typeof e.data==='string'?bounded(e.data):null});
      };
      document.addEventListener(type,listen,true);
      disarm=()=>document.removeEventListener(type,listen,true);
    },
    finish(){disarm();return events;}
  };
})"""


class FormScene:
    def __init__(self, page, case, side, spec):
        self.page = page
        self.session = page.context.new_cdp_session(page)
        self.spec = spec
        try:
            frame = self.session.send("Page.getFrameTree")["frameTree"]["frame"]["id"]
            world = self.session.send("Page.createIsolatedWorld", {
                "frameId": frame, "worldName": "Gargli form " + secrets.token_hex(12)})
            region = case[side+"_selector"]
            if case.get("content_surface") and region.strip().lower() in {"body","html",":root"}:
                region = case["content_surface"][side+"_selector"]
            options = {"region": region, "controls": spec["controls"], "widgets": design_controls._SELECTOR,
                       "excluded":[e[side+"_selector"] for e in case.get("excluded_regions",()) if e.get(side+"_selector")]}
            result = self.session.send("Runtime.evaluate", {
                "contextId":world["executionContextId"], "expression":_SCENE + "(" + json.dumps(options) + ")"})
            if "exceptionDetails" in result:
                raise ValueError("Form controls are missing, repeated, hidden or outside their retained region.")
            self.handle = result["result"]["objectId"]
        except BaseException:
            self.session.detach()
            raise

    def call(self, method, *args, reference=False):
        result = self.session.send("Runtime.callFunctionOn",{
            "objectId":self.handle,"functionDeclaration":"function(...args){return this."+method+"(...args)}",
            "arguments":[{"value":arg} for arg in args],"returnByValue":not reference})
        if "exceptionDetails" in result:
            raise ValueError("A required form observation was absent, ambiguous or changed identity.")
        return result["result"].get("objectId" if reference else "value")

    def control(self, index):
        value = self.call("describe", index)
        node = self.call("node",index,reference=True)
        try:
            backend = self.session.send("DOM.describeNode",{"objectId":node})["node"]["backendNodeId"]
            tree = self.session.send("Accessibility.getPartialAXTree",{"backendNodeId":backend,"fetchRelatives":False})
        finally:
            self.session.send("Runtime.releaseObject",{"objectId":node})
        rows = [r for r in tree["nodes"] if r.get("backendDOMNodeId")==backend and not r.get("ignored")]
        if len(rows)!=1:
            raise ValueError("Chromium could not identify the form accessibility node.")
        ax = rows[0]
        value.update(role=ax["role"]["value"],name=ax.get("name",{}).get("value",""),
                     id=self.spec["controls"][index]["id"])
        return value

    def tabs(self, target=None):
        self.call("restart")
        # Preserve the real entry focus. If Tab leaves the page, the body
        # boundary identifies the first subsequent widget even when capture
        # began mid-sequence. A trapped dialog retains its actual entry focus.
        initial=self.call("visit")
        points=[initial]
        deadline=time.monotonic()+10
        for _ in range(514):
            self.page.keyboard.press("Tab")
            point=self.call("visit")
            if target is not None and point["index"]==target:
                return True
            if point["seen"]:
                if target is not None:
                    return False
                boundary=next((i for i,p in enumerate(points) if p["boundary"]),None)
                if boundary is not None:
                    points=points[boundary+1:]+points[:boundary]
                return [p["index"] for p in points if p["index"]>=0]
            points.append(point)
            if time.monotonic()>deadline:
                break
        raise ValueError("The form Tab traversal exceeded the observation budget.")

    def point(self, expectations):
        return [self.call("outcome",e) for e in expectations]

    def step(self, step, index, original):
        # Do not send input if the approved control/effect no longer has its
        # precondition. The scorer still reports that observed difference.
        before=self.point(step["expect"])
        expected=[e["before"] for e in step["expect"]]
        action,key=step["action"],step.get("key")
        event_key={"Space":" ","Shift+Tab":"Tab"}.get(key,key)
        selector=self.spec["controls"][index]["selector"]
        trusted=at_control=focused=False
        actual_key=actual_text=None
        h=control_forms.value_digest
        if before!=expected:
            return {"control":step["control"],"action":action,"trusted":False,"at_control":False,
                    "focused":False,"key":None,"text_sha256":None,"before":[h(v) for v in before],"after":None}
        after=before
        if action=="click" or self.tabs(index):
            if self.point(step["expect"])!=before:
                raise ValueError("The approved form effect changed while focusing its control.")
            actual=self.control(index)
            fixed=("id","role","name","disabled","position","parent","sibling")
            if any(actual.get(k)!=original.get(k) for k in fixed):
                raise ValueError("The form focus no longer identifies the frozen widget.")
            self.call("arm",index,action,key)
            if action=="press":
                self.page.keyboard.press(key)
            elif action=="click":
                self.page.locator("css="+selector).click(timeout=3000)
            elif action=="fill":
                self.page.keyboard.press("ControlOrMeta+a")
                if step["text"]:
                    self.page.keyboard.type(step["text"])
                else:
                    self.page.keyboard.press("Backspace")
            events=self.call("finish")
            trusted=bool(events) and (action=="fill" or len(events)==1)
            at_control=trusted and all(e["at"] for e in events)
            focused=trusted and all(e["focused"] for e in events)
            if action=="press":
                actual_key=({" ":"Space"}.get(events[0]["key"],events[0]["key"]) if events else None)
                trusted=trusted and events[0]["key"]==event_key
            elif action=="fill":
                actual_text=h("".join(e["data"] or "" for e in events))
            deadline=time.monotonic()+1.5
            expected_after=[e["after"] for e in step["expect"]]
            while True:
                after=self.point(step["expect"])
                if after==expected_after or time.monotonic()>=deadline:
                    break
                self.page.wait_for_timeout(30)
        return {"control":step["control"],"action":action,"trusted":trusted,"at_control":at_control,
                "focused":focused,"key":actual_key,"text_sha256":actual_text,
                "before":[h(v) for v in before],"after":[h(v) for v in after]}


def capture(binding, side, page, case, frame):
    row = case["form_contract"]
    spec=row[side]
    with _unchanged_document(page) as check:
        scene=FormScene(page,case,side,spec)
        try:
            originals=[scene.control(i) for i in range(len(spec["controls"]))]
            reached=scene.tabs()
            tab_order=[spec["controls"][i]["id"] for i in reached]
            if [scene.control(i) for i in range(len(originals))]!=originals:
                raise ValueError("Form controls changed while measuring their initial Tab traversal.")
            controls=[]
            for i, item in enumerate(originals):
                sample=dict(item)
                sample["tabbable"]=i in reached
                for field in ("visible_text","placeholder","value","name"):
                    sample[field+"_sha256"]=control_forms.value_digest(sample.pop(field))
                controls.append(sample)
            evidence={"id":row["id"],"binding_sha256":control_forms.binding_digest(row,side,binding),
                      "controls":controls,"steps":[],"tab_order":tab_order}
            if not control_forms.initial_errors(spec,controls,frame["controls"],frame["boxes"],tab_order):
                indexes={c["id"]:i for i,c in enumerate(spec["controls"])}
                for step in spec["steps"]:
                    i=indexes[step["control"]]
                    current=scene.control(i)
                    if any(current[k]!=originals[i][k] for k in ("id","role","name","disabled","parent")):
                        raise ValueError("A form action no longer addresses the same approved widget.")
                    sample=scene.step(step,i,originals[i])
                    evidence["steps"].append(sample)
                    check()
                    expected=[control_forms.value_digest(e["after"]) for e in step["expect"]]
                    if not sample["trusted"] or not sample["at_control"] or sample["after"]!=expected:
                        break
            return evidence
        finally:
            scene.session.detach()


def compare(case, reference, target, left, right, *, binding, batch):
    """Compare only the declared role adaptations after both observations have passed."""
    contract=case["form_contract"]
    issues={side:errors for side,observation,frame in (("reference",left,reference),("target",right,target))
            if (errors:=control_forms.score(contract,side,observation,frame,binding))}
    if not issues:
        for a,b in zip(left["controls"],right["controls"],strict=True):
            if a["id"]!=b["id"] or a["position"]!=b["position"]:
                issues.setdefault("target",[]).append("order")
            if any(abs(x-y)>case.get("geometry_tolerance_px",1) for x,y in zip(a["bounds"],b["bounds"],strict=True)):
                issues.setdefault("target",[]).append("form_bounds")
    result={"id":contract["id"],"status":"FAIL" if issues else "PASS","differences":issues}
    if issues:
        return target,[result]
    controls=list(target.controls)
    for source,product in zip(contract["reference"]["controls"],contract["target"]["controls"],strict=True):
        index=product["position"]-1
        original=reference.controls[source["position"]-1]
        row=controls[index]
        capabilities=dict(row["capabilities"])
        states=dict(row["states"])
        approved=set()
        if source["role"]!=product["role"]:
            # Representation-specific capabilities. Other flags, including required,
            # disabled, readonly and actual editability, still have to agree.
            roles={source["role"],product["role"]}
            if roles <= {"textbox","spinbutton","combobox"}:
                approved.update(("input_kind","multiple"))
                # A native select exposes no readOnly property.
                if not original["capabilities"].get("readonly") and not capabilities.get("readonly"):
                    approved.add("readonly")
                    # Chromium exposes readOnly=false for a textbox, but omits
                    # the AX property for some editable number/list fields.
                    if original["states"]["readonly"] in (None,False) and states["readonly"] in (None,False):
                        states["readonly"]=original["states"]["readonly"]
                # Native closed single selection exposes collapsed, a textbox does not.
                if roles=={"textbox","combobox"} and original["states"]["expanded"] in (None,False) and states["expanded"] in (None,False):
                    states["expanded"]=original["states"]["expanded"]
            elif roles <= {"button","toggleButton","link"}:
                approved.add("button_action")
                if "link" in roles:
                    approved.update(("destination","browsing_context","download"))
        if source["tabbable"]!=product["tabbable"]:
            approved.add("tab_index")
        if source["pressed"]!=product["pressed"]:
            states["pressed"]=original["states"]["pressed"]
        for key in approved:
            if key in original["capabilities"]:
                capabilities[key]=original["capabilities"][key]
            else:
                capabilities.pop(key,None)
        controls[index]={**row,"role":original["role"],"name":original["name"],
                         "states":states,"capabilities":capabilities}
    return replace(target,controls=controls),[result]
