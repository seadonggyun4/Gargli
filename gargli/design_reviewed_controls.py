"""Case-bound Chromium proof for reviewed button names and static-to-button slots."""
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
import json
import math
import secrets
import time

from . import control_effects, design_controls, inputs


# Run in an isolated Chromium world, so page JavaScript cannot manufacture
# focus events or substitute its own querySelector / checkVisibility functions.
_SCENE = r"""(options => {
  const visible = node => node.getClientRects().length > 0 &&
    node.checkVisibility({checkVisibilityCSS:true,checkOpacity:true});
  const select = selector => [...document.querySelectorAll(selector)].filter(visible);
  const unique = selector => {
    const nodes = select(selector);
    if (nodes.length !== 1) throw Error('Missing or ambiguous reviewed selector.');
    return nodes[0];
  };
  const root = unique(options.region), node = unique(options.selector);
  const excluded = el => options.excluded.some(selector => el.closest(selector));
  if (!root.contains(node) || excluded(node)) throw Error('Outside retained region.');
  const staticPeers = options.staticPeers.map(([id,selector]) => ({id,selector,node:unique(selector)}));
  if (staticPeers.some((a,i) => staticPeers.some((b,j) => i!==j && a.node.contains(b.node))))
    throw Error('Static controls must resolve to distinct, non-nested nodes.');
  const describe = () => {
    const widgets = [...root.querySelectorAll(options.widgets)].filter(visible);
    if (root.matches(options.widgets)) widgets.unshift(root);
    const position = item => widgets.filter(el => el.compareDocumentPosition(item) &
                                     Node.DOCUMENT_POSITION_FOLLOWING).length + 1;
    const slot = position(node);
    const widget = node.matches(options.widgets);
    const isStatic = !widget && !node.closest(options.widgets) && !node.querySelector(options.widgets)
      && !node.hasAttribute('role') && !node.hasAttribute('tabindex') && !node.isContentEditable
      && !node.closest('[aria-hidden="true" i],[inert]') && !node.hasAttribute('onclick')
      && /^(SPAN|DIV|P|SMALL|STRONG|B|EM|TD|TH|LI|LABEL)$/.test(node.tagName)
      && !(node instanceof HTMLLabelElement && node.control);
    const box=node.getBoundingClientRect(), origin=root.getBoundingClientRect();
    const description = {position:slot,widget,static:isStatic,text:node.innerText,
      bounds:[box.x-origin.x,box.y-origin.y,box.width,box.height],
      tab_index:node.tabIndex, disabled:node.matches(':disabled,[aria-disabled="true" i]'),
      plain_action:options.navLink ? node instanceof HTMLAnchorElement && node.hasAttribute('href')
        && (node.target==='' || node.target==='_self') && !node.hasAttribute('download') :
        node instanceof HTMLButtonElement ? (!node.form || node.type === 'button') :
        (node.matches('[role="button" i]') && !node.closest('a[href],form,[contenteditable="true"]'))};
    if (staticPeers.length) {
      if (staticPeers.some(p => !root.contains(p.node) || excluded(p.node) || unique(p.selector)!==p.node))
        throw Error('The static group no longer identifies the same visible source nodes.');
      const ordered = [...staticPeers].sort((a,b) => {
        if (a.node===b.node) return 0;
        return a.node.compareDocumentPosition(b.node) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1;
      });
      description.static_sequence = ordered.map(p => [p.id,position(p.node)]);
    }
    if (typeof description.text !== 'string' || description.text.length > 8192)
      throw Error('Unbounded visible text.');
    return description;
  };
  const seen = new Set(), keys = [];

  const stillSelected = () => node.isConnected && root.isConnected && unique(options.selector)===node &&
    root.contains(node) && !excluded(node);
  const keydown = event => {
    if (event.isTrusted && event.key !== 'Tab' && keys.length < 3)
      keys.push({key:event.key, at_control:event.target === node && document.activeElement===node});
  };
  document.addEventListener('keydown',keydown,true);
  return {
    describe, node,
    next() {
      if (!stillSelected()) throw Error('Control changed during focus observation.');
      const el=document.activeElement;
      if (el===node) return 'reached';
      if (seen.has(el)) return 'cycle';
      seen.add(el);
      return 'continue';
    },
    outcome() {
      const found = select(options.outcome);
      if (found.length>1) throw Error('Ambiguous reviewed outcome.');
      if (!found.length) return null;
      const e=found[0];
      if (excluded(e) || !(root.contains(e) || e.closest('dialog[open],[role="dialog"],[role="alertdialog"]')))
        throw Error('Outcome is outside the reviewed view.');
      const value=e.innerText;
      if (typeof value !== 'string' || value.length>8192) throw Error('Unbounded outcome.');
      return value;
    },
    observedKeys(){return keys;},
    armInput(binding, key) {
      const isClick=key==='Click';
      const listen = e => {
        if (!e.isTrusted || (isClick && (e.button!==0 || e.detail<1))) return;
        const value={key:isClick?'Click':['Enter',' '].includes(e.key)?e.key:'Other',at_control:node.contains(e.target) &&
          document.activeElement===node && stillSelected()};
        globalThis[binding](JSON.stringify(value));
      };
      const event=isClick?'click':'keydown';
      document.addEventListener(event,listen,true);
      this.disarm=()=>document.removeEventListener(event,listen,true);
    },
    dispose(){document.removeEventListener('keydown',keydown,true);}
  };
})"""


def _text_sha(value):
    return None if value is None else sha256(value.encode("utf-8")).hexdigest()


def _digest(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _shared_static_groups(contracts):
    by_slot = {}
    for row in contracts:
        if row["reference"]["kind"] == "static" or "after_static" in row:
            by_slot.setdefault(row["reference"]["position"], []).append(row)
    return {row["id"]:group for group in by_slot.values() if len(group) > 1 for row in group}


class _Scene:
    def __init__(self, page, spec, case, side, peers):
        self.page = page
        self.session = page.context.new_cdp_session(page)
        try:
            frame_info = self.session.send("Page.getFrameTree")["frameTree"]["frame"]
            frame = frame_info["id"]
            self.loader = frame_info["loaderId"]
            realm = self.session.send("Page.createIsolatedWorld", {
                "frameId": frame, "worldName": "Gargli reviewed control " + secrets.token_hex(12)})
            source = case[side + "_selector"]
            surface = case.get("content_surface")
            if surface and source.strip().lower() in {"body", "html", ":root"}:
                source = surface[side + "_selector"]
            options = {"region":source, "selector":spec["selector"], "widgets":design_controls._SELECTOR,
                       "navLink":spec["role"]=="link" and spec.get("outcome",{}).get("kind")=="navigation",
                       "staticPeers":[[p["id"],p["reference"]["selector"]] for p in peers],
                       "outcome":spec.get("outcome", {}).get("selector"),
                       "excluded":[r[side + "_selector"] for r in case.get("excluded_regions", ())
                                   if r.get(side + "_selector")]}
            self.context_id = realm["executionContextId"]
            result = self.session.send("Runtime.evaluate", {
                "contextId":realm["executionContextId"], "expression":_SCENE+"("+json.dumps(options)+")"})
            if "exceptionDetails" in result or "objectId" not in result["result"]:
                raise ValueError("Missing or ambiguous reviewed control evidence.")
            self.handle = result["result"]["objectId"]
            self.element = self.session.send("Runtime.callFunctionOn", {
                "objectId":self.handle,"functionDeclaration":"function(){return this.node;}"})["result"]["objectId"]
            self.backend = self.session.send("DOM.describeNode",{
                "objectId":self.element})["node"]["backendNodeId"]
            self.static = spec["kind"] == "static"
        except BaseException:
            self.session.detach()
            raise

    def describe(self):
        description = self.call("return this.describe()")
        tree = self.session.send("Accessibility.getPartialAXTree", {
            "backendNodeId":self.backend,"fetchRelatives":False})["nodes"]
        nodes = [node for node in tree if node.get("backendDOMNodeId") == self.backend]
        if len(nodes) != 1:
            raise ValueError("Chromium did not identify the selected accessible node.")
        ax = nodes[0]
        description.update(ax_role=ax.get("role",{}).get("value","none"),
                           ax_name=ax.get("name",{}).get("value",""),
                           exposed=not ax.get("ignored",False))
        if self.static:
            # Event listeners need the node's main-world wrapper for Chromium
            # to report application listeners registered in that context.
            node = self.session.send("DOM.resolveNode", {"backendNodeId":self.backend})["object"]
            try:
                listeners = self.session.send("DOMDebugger.getEventListeners", {
                    "objectId":node["objectId"],"depth":1,"pierce":True})["listeners"]
            finally:
                self.session.send("Runtime.releaseObject", {"objectId":node["objectId"]})
            if any(row["type"] in ("click","pointerup","pointerdown","mousedown","mouseup",
                                   "keydown","keyup","keypress","touchstart","touchend") for row in listeners):
                description["static"] = False
        return description

    def call(self, body):
        response = self.session.send("Runtime.callFunctionOn", {
            "objectId":self.handle, "functionDeclaration":"function(){"+body+"}", "returnByValue":True})
        if "exceptionDetails" in response:
            raise ValueError("The reviewed control could not be measured.")
        return response["result"].get("value")

    def input(self, spec):
        """Keep a trusted browser event receipt even if the input destroys its document."""
        events = []
        binding = "gargliInput" + secrets.token_hex(16)
        def observed(event):
            if event["executionContextId"] == self.context_id and event["name"] == binding and len(events)<3:
                events.append(json.loads(event["payload"]))
        self.session.on("Runtime.bindingCalled", observed)
        try:
            self.session.send("Runtime.enable")
            self.session.send("Runtime.addBinding",{"name":binding,"executionContextId":self.context_id})
            self.call("this.armInput("+json.dumps(binding)+","+json.dumps(spec["key"])+")")
            if spec["key"]=="Click":
                self.page.locator(spec["selector"]).click(timeout=3000)
            else:
                self.page.keyboard.press(spec["key"])
            # Drain pending browser events. The old JS context may have gone away.
            self.session.send("Page.getFrameTree")
            return events
        finally:
            try:
                if self.session.send("Page.getFrameTree")["frameTree"]["frame"]["loaderId"]==self.loader:
                    self.call("if(this.disarm)this.disarm()")
                self.session.send("Runtime.removeBinding",{"name":binding})
            finally:
                self.session.remove_listener("Runtime.bindingCalled",observed)

    def close(self):
        try:
            if self.session.send("Page.getFrameTree")["frameTree"]["frame"]["loaderId"]==self.loader:
                self.call("this.dispose()")
        finally:
            self.session.detach()


@contextmanager
def _unchanged_document(page, navigation=None):
    """Reject extra effects even if the URL returns to its original spelling."""
    start = page.url
    pages = page.context.pages
    events = []
    def changed(*args):
        if not events:
            events.append(True)
    def moved(frame):
        if navigation is None or not navigation["started"] or frame!=page.main_frame:
            changed()
        else:
            navigation["moves"]+=1
            if navigation["moves"]>1:
                changed()
    def dialog(value):
        changed()
        value.dismiss()
    listeners = [(page,"framenavigated",moved),(page,"download",changed),(page,"dialog",dialog),
                 (page,"frameattached",changed),(page,"pageerror",changed),(page.context,"page",changed)]
    for owner,event,handler in listeners:
        owner.on(event,handler)
    try:
        def check():
            permitted_move = navigation and navigation["started"] and navigation["moves"]==1
            if events or (page.url != start and not permitted_move) or pages != page.context.pages or len(page.frames) != 1:
                raise ValueError("The reviewed action changed the observed document or opened another surface.")
        yield check
        check()
    finally:
        for owner,event,handler in listeners:
            owner.remove_listener(event,handler)


def _focus(page, scene):
    # Observe a real sequential Tab cycle, including controls outside the region.
    # Starting already focused is not evidence that this control is tabbable.
    deadline = time.monotonic() + 10
    for _ in range(514):
        if time.monotonic() > deadline:
            break
        page.keyboard.press("Tab")
        result = scene.call("return this.next()")
        if result == "reached":
            return True
        if result == "cycle":
            return False
    raise ValueError("Tab traversal exceeded the reviewed control observation budget.")


def _one(page, case, side, contract, frame, peers, used_static_nodes, typed_action):
    spec = contract[side]
    scene = _Scene(page,spec,case,side,peers)
    try:
        if spec["kind"] == "static":
            if scene.backend in used_static_nodes:
                raise ValueError("Different reviewed labels reused the same source DOM node.")
            used_static_nodes.add(scene.backend)
        data = scene.describe()
        reached = _focus(page, scene)
        focused = scene.describe()
        sample = {k:data[k] for k in ("position","widget","static","tab_index","disabled","plain_action","bounds")}
        if peers:
            sample["static_sequence"] = data["static_sequence"]
        if sample["widget"]:
            index = sample["position"] - 1
            if not 0 <= index < len(frame["boxes"]) or frame["boxes"][index] != sample["bounds"]:
                raise ValueError("The selected widget geometry differs from the frozen browser frame.")
        sample.update(id=contract["id"], text_sha256=_text_sha(data["text"]), ax_role=data["ax_role"],
                      ax_name_sha256=_text_sha(data["ax_name"]), exposed=data["exposed"],
                      focus_reached=reached, focus_changes=sorted(k for k in data if data[k] != focused[k]),
                      activation=None)
        # Do not act on a different or misconfigured widget, even if the supplied
        # selector happens to match. Its independent observation still reports FAIL.
        if spec["kind"] == "workflow" and not _initial_errors(spec, sample, frame["controls"], peers):
            sample["activation"] = typed_action(contract, None)
            return sample
        if spec["kind"] == "activate" and not _initial_errors(spec, sample, frame["controls"], peers):
            if "kind" in spec["outcome"]:
                sample["activation"] = typed_action(contract,lambda: scene.input(spec))
                return sample
            before = scene.call("return this.outcome()")
            if before != spec["outcome"]["before"]:
                sample["activation"] = {"before":_text_sha(before),"keys":[],"after":_text_sha(before)}
                return sample
            page.keyboard.press(spec["key"])
            deadline = time.monotonic() + 1.5
            while True:
                after = scene.call("return this.outcome()")
                if after == spec["outcome"]["after"] or time.monotonic() >= deadline:
                    break
                page.wait_for_timeout(35)
            sample["activation"] = {"before":_text_sha(before),"after":_text_sha(after),
                                    "keys":scene.call("return this.observedKeys()")}
        return sample
    finally:
        scene.close()


def capture(page, case, side, frame, measure_restored, reset_state, *, request=None,
            print_backend=None,navigation_started=None,navigation_finished=None,workflow_backend=None):
    contracts = case["control_contracts"]
    def interactive(row):
        spec = row[side]
        return spec["kind"] == "activate" or spec["kind"] == "workflow" and not spec["workflow"]["disabled"]

    if sum(interactive(c) for c in contracts)>1 and not callable(reset_state):
        raise ValueError("Multiple reviewed actions require a same-document reset_state(page) observer.")
    # Inspect disabled and static witnesses first. They receive only Tab traversal.
    def order(row):
        spec=row[side]
        return 2 if spec.get("outcome",{}).get("kind")=="navigation" else int(interactive(row))
    ordered = sorted(contracts,key=order)
    samples = {}
    groups = _shared_static_groups(contracts) if side == "reference" else {}
    used_static_nodes = set()
    navigation={"started":False,"moves":0}
    def typed_action(contract,trigger):
        from . import control_navigation, control_print, design_states
        if contract[side]["kind"] == "workflow":
            if not callable(workflow_backend) or request is None:
                raise ValueError("The registered workflow requires a trusted observation adapter.")
            ctx = {"binding": design_states._binding(request,contract["parent"],case["id"]),
                   "side":side, "control_id":contract["id"]}
            return workflow_backend(page, context=ctx, spec=contract[side])
        outcome=contract[side]["outcome"]
        if outcome["kind"]=="navigation":
            def start():
                if navigation_started:
                    navigation_started(page)
                navigation["started"]=True
                return trigger()
            binding=design_states._binding(request,contract["parent"],case["id"])
            proof=control_navigation.capture(request,binding,side,contract["id"],outcome,page,start)
            if navigation_finished:
                navigation_finished(page)
            return proof
        activated=[]
        def press():
            if activated:
                raise ValueError("Expected one native print activation.")
            activated.extend(trigger())
            return activated
        proof=control_print.capture(request,contract["parent"],case["id"],side,contract["id"],
                                    page,outcome,press,print_backend)
        return {"kind":"print_job","input":activated,"proof":proof}
    with _unchanged_document(page,navigation) as check:
        activated = False
        for contract in ordered:
            if activated:
                reset_state(page)
                check()
                current = measure_restored()
                # The caller restores the post-action initial state. Actions from
                # the original setup must not be reissued during this fingerprint.
                if any(current[key] != frame[key] for key in frame if key != "effects"):
                    raise ValueError("The original observed state was not restored for the next control.")
            sample = _one(page,case,side,contract,frame,groups.get(contract["id"],()),used_static_nodes,typed_action)
            samples[contract["id"]] = sample
            check()
            activation=sample["activation"]
            activated = bool(activation and (interactive(contract) if contract[side]["kind"]=="workflow"
                                             else activation.get("input",activation.get("keys"))))
    return [samples[contract["id"]] for contract in contracts]


def _initial_errors(spec, sample, controls, peers=()):
    static = spec["kind"] == "static"
    workflow = spec["kind"] == "workflow"
    disabled = spec["workflow"]["disabled"] if workflow else spec["kind"] == "disabled"
    reachable = not (static or disabled)
    errors = ["focus_changed_control"] if sample["focus_changes"] else []
    if peers:
        ids = [row["id"] for row in peers]
        sequence = sample["static_sequence"]
        if (not isinstance(sequence,list) or len(sequence) != len(ids) or any(
                not isinstance(entry,list) or len(entry)!=2 or not isinstance(entry[0],str) or
                type(entry[1]) is not int or not 1 <= entry[1] <= 513 for entry in sequence)
                or {entry[0] for entry in sequence} != set(ids)):
            raise ValueError("Missing, duplicated or unrelated static sibling observations.")
        if sequence != [[key,spec["position"]] for key in ids]:
            errors.append("static_order")
    if sample["position"] != spec["position"]:
        errors.append("order")
    if sample["text_sha256"] != _text_sha(spec["visible_text"]):
        errors.append("visible_text")
    if sample["widget"] == static or static and not sample["static"]:
        errors.append("role")
    if static and (sample["ax_role"] in design_controls._WIDGET_ROLES or
                   sample["ax_name_sha256"] != _text_sha("")):
        errors.append("static_semantics")
    if not static and sample["widget"]:
        index = sample["position"] - 1
        if not 0 <= index < len(controls):
            raise ValueError("Reviewed slot outside captured Chromium control inventory.")
        row = controls[index]
        if (sample["ax_role"] != row["role"] or sample["ax_name_sha256"] != _text_sha(row["name"])
                or sample["exposed"] != row["states"]["exposed"]):
            raise ValueError("The selected AX node does not match the captured widget slot.")
        if row["role"] != spec["role"] or not row["states"]["exposed"]:
            errors.append("role")
        if row["name"] != spec["name"]:
            errors.append("accessible_name")
        if (row["states"]["disabled"] in (True, "true")) != disabled or row["capabilities"]["inert"]:
            errors.append("disabled")
        if workflow and spec["role"] in ("checkbox", "textbox"):
            if spec["role"] == "checkbox":
                checked = row["states"].get("checked")
                if checked not in (True, False, "true", "false") or (checked in (True, "true")) != spec["workflow"]["initial"]:
                    errors.append("checked")
            elif not disabled and row["capabilities"].get("readonly"):
                errors.append("readonly")
        elif not sample["plain_action"] or row["capabilities"].get("button_action","button") != "button":
            errors.append("button_action")
    if sample["disabled"] != disabled:
        errors.append("disabled")
    if sample["focus_reached"] != reachable:
        errors.append("tab_focus")
    if static and sample["tab_index"] >= 0 or reachable and sample["tab_index"] != 0:
        errors.append("tab_index")
    return list(dict.fromkeys(errors))


def _evidence(spec, sample, controls, peers=(), *, binding=None, side=None):
    inputs.fields(sample,("id","position","text_sha256","widget","static","tab_index","disabled","plain_action",
                          "focus_reached","focus_changes","bounds","ax_role","ax_name_sha256","exposed","activation",
                          *(("static_sequence",) if peers else ())))
    if (type(sample["position"]) is not int or not 1 <= sample["position"] <= 513 or
            type(sample["tab_index"]) is not int or not _digest(sample["text_sha256"]) or
            not _digest(sample["ax_name_sha256"]) or not isinstance(sample["ax_role"],str) or
            not 1 <= len(sample["ax_role"]) <= 64 or
            any(type(sample[f]) is not bool for f in ("widget","static","disabled","plain_action","focus_reached","exposed"))):
        raise ValueError("Malformed reviewed control observation.")
    bounds = sample["bounds"]
    if (not isinstance(bounds,list) or len(bounds)!=4 or
            any(type(n) not in (float,int) or not math.isfinite(n) or abs(n)>1_000_000 for n in bounds) or
            min(bounds[2:])<=0):
        raise ValueError("Incomplete reviewed control bounds.")
    changes = sample["focus_changes"]
    if (not isinstance(changes,list) or len(changes)>13 or not all(isinstance(k,str) for k in changes)
            or len(changes)!=len(set(changes)) or not set(changes) <= {
                "ax_role","ax_name","exposed","position","bounds","widget","static","text","tab_index","disabled","plain_action",
                *(("static_sequence",) if peers else ())}):
        raise ValueError("Invalid focused-control observation.")
    errors = _initial_errors(spec, sample, controls, peers)
    activation = sample["activation"]
    if spec["kind"] == "workflow" and not errors:
        return control_effects.verify(binding, side, sample["id"], spec, activation)
    if spec["kind"] != "activate" or errors:
        if activation is not None:
            raise ValueError("Unexpected activation of an unverified control.")
        return errors
    outcome = spec["outcome"]
    if "kind" in outcome:
        from . import control_navigation, control_print
        if (not isinstance(activation,dict) or not isinstance(activation.get("input"),list)
                or len(activation["input"])>3):
            raise ValueError("Missing input from the selected control.")
        for entry in activation["input"]:
            inputs.fields(entry,("key","at_control"))
            if entry["key"] not in ("Enter"," ","Click","Other") or type(entry["at_control"]) is not bool:
                raise ValueError("Malformed reviewed input receipt.")
        event = {"Enter":"Enter","Space":" ","Click":"Click"}[spec["key"]]
        issues=[] if activation["input"] == [{"key":event,"at_control":True}] else ["trusted_input"]
        if outcome["kind"]=="navigation":
            return issues+control_navigation.verify(binding,side,sample["id"],outcome,activation)
        inputs.fields(activation,("kind","input","proof"))
        if activation["kind"]!="print_job" or binding is None:
            raise ValueError("Missing bound native print observation.")
        return issues+control_print.verify(binding,side,sample["id"],outcome,activation["proof"])
    inputs.fields(activation, ("before","after","keys"))
    if (any(v is not None and not _digest(v) for v in (activation["before"],activation["after"])) or
            not isinstance(activation["keys"],list) or len(activation["keys"])>3):
        raise ValueError("Incomplete reviewed action evidence.")
    for step in activation["keys"]:
        inputs.fields(step,("at_control","key"))
        if type(step["at_control"]) is not bool or not isinstance(step["key"],str) or len(step["key"])>64:
            raise ValueError("Malformed keyboard observation.")
    outcome = spec["outcome"]
    if activation["before"] != _text_sha(outcome["before"]):
        return ["initial_outcome"]
    key = {"Space":" ","Enter":"Enter"}[spec["key"]]
    if activation["keys"] != [{"key":key,"at_control":True}]:
        return ["trusted_key"]
    if activation["after"] != _text_sha(outcome["after"]):
        return ["action_outcome"]
    return []


def compare(case, reference, target, left, right, *, binding=None,batch=None):
    """Validate actual per-side slots and project only independently proved differences."""
    contracts = case["control_contracts"]
    ids = [c["id"] for c in contracts]
    if (not isinstance(left,list) or not isinstance(right,list) or
            [s.get("id") for s in left if isinstance(s,dict)] != ids or
            [s.get("id") for s in right if isinstance(s,dict)] != ids or
            len(left)!=len(ids) or len(right)!=len(ids)):
        raise ValueError("Incomplete or reordered reviewed-control inventory.")
    diagnostics = []
    static_groups = _shared_static_groups(contracts)
    insertions, renames, navigations = {}, {}, {}
    for contract,ref,product in zip(contracts,left,right,strict=True):
        a,b=contract["reference"],contract["target"]
        issues={side:errors for side,spec,sample,rows in (
            ("reference",a,ref,reference.controls),("target",b,product,target.controls))
            if (errors:=_evidence(spec,sample,rows,static_groups.get(contract["id"],()) if side=="reference" else (),
                                  binding=binding,side=side))}
        for observed,frame in ((ref,reference),(product,target)):
            slot = observed["position"] - 1
            if observed["widget"] and (slot >= len(frame.control_boxes) or frame.control_boxes[slot] != observed["bounds"]):
                raise ValueError("Reviewed bounds do not belong to the captured native widget.")
        if any(abs(v-u) > case.get("geometry_tolerance_px",1)
               for v,u in zip(ref["bounds"],product["bounds"],strict=True)):
            issues.setdefault("target",[]).append("bounds")
        index=b["position"]-1
        outcome=a.get("outcome",{}).get("kind")
        diagnostic = {"id": contract["id"]}
        if outcome == "print_job":
            # Previously frozen print jobs inherited their preview threshold.
            tolerance = contract.get("pdf_max_changed_fraction", case.get("max_changed_fraction", 0))
            diagnostic["pdf_max_changed_fraction"] = tolerance
            if not issues:
                from . import control_print
                delta = control_print.compare(ref["activation"]["proof"], product["activation"]["proof"],
                                              tolerance, batch)
                if delta:
                    issues["target"] = delta
        if not issues:
            if a["kind"]=="static":
                insertions[index]=a["position"]-1
            else:
                renames[index]=(a["position"]-1,a["name"])
                if outcome=="navigation":
                    navigations[index]=reference.controls[a["position"]-1]
        diagnostics.append({**diagnostic, "status":"FAIL" if issues else "PASS", "differences":issues})
    # Preserve strict alignment for all other slots. A static→button insertion
    # cannot account for removal, movement or replacement of a different widget.
    # The approved slot map is independent of an earlier button's action outcome.
    # Projection below still requires the evidence of every insertion to pass.
    static_slots = {c["target"]["position"]-1 for c in contracts if c["reference"]["kind"]=="static"}
    for contract,result in zip(contracts,diagnostics,strict=True):
        index=contract["target"]["position"]-1
        if result["status"]=="PASS" and index-sum(i<index for i in static_slots)!=contract["reference"]["position"]-1:
            result.update(status="FAIL",differences={"target":["order"]})
    if any(result["status"]!="PASS" for result in diagnostics):
        return target,diagnostics
    current,boxes=[],[]
    for i,(row,box) in enumerate(zip(target.controls,target.control_boxes,strict=True)):
        if i not in insertions:
            projected={**row,"name":renames[i][1]} if i in renames else row
            if i in navigations:
                original=navigations[i]
                # Independently proved links and buttons may have different reviewed
                # destinations. All unrelated capabilities and AX states remain comparable.
                approved={"destination","button_action","browsing_context","download"}
                capabilities={k:v for k,v in row["capabilities"].items() if k not in approved}
                capabilities.update({k:v for k,v in original["capabilities"].items() if k in approved})
                projected={**projected,"role":original["role"],"capabilities":capabilities}
            current.append(projected)
            boxes.append(box)
    return replace(target,controls=current,control_boxes=boxes),diagnostics
