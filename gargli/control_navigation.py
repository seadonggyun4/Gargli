"""Reviewed single-control navigation, with exact route and ordered landing-state evidence."""
from hashlib import sha256
from pathlib import Path
import posixpath
import re
import secrets
import time
from urllib.parse import unquote, urldefrag, urlsplit

from . import inputs


def _hash(value):
    return sha256(value.encode("utf-8")).hexdigest()


def validate(outcome):
    inputs.fields(outcome, ("kind", "mode", "url", "jurisdiction", "records"))
    path = outcome["url"]
    if not isinstance(path, str) or not path or len(path) > 2048 or not path.isascii():
        raise ValueError("Navigation requires a bounded percent-encoded relative or site-root path.")
    parts = urlsplit(path)
    if (outcome["kind"]!="navigation" or parts.scheme or parts.netloc or path.startswith("//") or not parts.path
            or path.endswith(("?", "#")) or any(ch.isspace() or ord(ch)<32 or ord(ch)==127 for ch in path)
            or re.search(r"%(?![0-9a-fA-F]{2})",path) or "\\" in unquote(path)
            or any(ord(ch)<32 or ord(ch)==127 for ch in unquote(path))
            or any(p in (".", "..") for p in unquote(parts.path).split("/"))
            or outcome["mode"] not in ("document","spa")):
        raise ValueError("Navigation requires an exact same-origin path, query, fragment and mode.")
    jurisdiction, records = outcome["jurisdiction"], outcome["records"]
    inputs.fields(jurisdiction, ("selector","text"))
    typed = records.get("kind") == "select-options" if isinstance(records, dict) else False
    inputs.fields(records, ("kind","selector","options") if typed else ("selector","values"))
    for node in (jurisdiction,records):
        if len(inputs.word(node["selector"])) > 512:
            raise ValueError("Invalid landing-state selector.")
    if len(inputs.word(jurisdiction["text"])) > 512:
        raise ValueError("Navigation requires a bounded exact jurisdiction.")
    if typed:
        options = records["options"]
        if not isinstance(options, list) or not 1 <= len(options) <= 512:
            raise ValueError("A select landing requires 1–512 reviewed options.")
        seen = set()
        for option in options:
            inputs.fields(option, ("label","value","disabled","hidden"))
            if (not all(isinstance(option[k],str) and len(option[k]) <= 512 and "\0" not in option[k]
                        for k in ("label","value")) or option["value"] in seen
                    or not all(type(option[k]) is bool for k in ("disabled","hidden"))):
                raise ValueError("Select options require distinct values, exact labels and boolean states.")
            seen.add(option["value"])
        return
    values = records["values"]
    if (not isinstance(values,list)
            or not 1 <= len(values) <= 128 or any(len(inputs.word(v))>512 for v in values)
            or len(values) != len(set(values))):
        raise ValueError("Navigation needs an exact jurisdiction and a bounded ordered list of distinct record identifiers.")


def _origin(parts):
    if parts.scheme not in ("file","https","http") or parts.username or parts.password:
        raise ValueError("Unexpected navigation origin.")
    return (parts.scheme,parts.netloc)


def _location(start, final, spec, stage):
    initial, landed = urlsplit(start), urlsplit(final)
    if _origin(landed) != _origin(initial):
        raise ValueError("The landing document left the reviewed origin.")
    if landed.scheme == "file" and not Path(unquote(landed.path)).resolve().is_relative_to(Path(stage).resolve()):
        raise ValueError("The landing document left the reviewed source directory.")
    path = landed.path
    if not spec["url"].startswith("/"):
        path = posixpath.relpath(path, posixpath.dirname(initial.path))
        if landed.path.endswith("/") and path != ".":
            path += "/"
    return path + ("?"+landed.query if landed.query else "") + ("#"+landed.fragment if landed.fragment else "")


_LANDING = """cfg => {
  const visible = s => [...document.querySelectorAll(s)].filter(e=>e.getClientRects().length &&
                                      e.checkVisibility({checkVisibilityCSS:true,checkOpacity:true}));
  const text = el => {
    const value=el.innerText;
    if (typeof value !== 'string' || value.length>512) throw Error('Unbounded landing marker.');
    return value;
  };
  if (cfg.records.kind==='select-options') {
    // A closed native dropdown has no rendered option boxes. Validate the
    // visible host first, then enumerate only its owned native option nodes.
    const regions=visible(cfg.jurisdiction.selector);
    const hosts=[...document.querySelectorAll(cfg.records.selector)];
    if(!regions.length || !hosts.length) return null;
    if(regions.length!==1 || hosts.length!==1) throw Error('Ambiguous select destination.');
    const select=hosts[0];
    if (!(select instanceof HTMLSelectElement) || select.multiple || select.size>1
        || select.matches(':disabled') || select.closest('[inert],[aria-hidden="true" i],[aria-disabled="true" i]')
        || select.tabIndex<0 || !select.checkVisibility({checkVisibilityCSS:true,checkOpacity:true})) {
      throw Error('Unavailable select destination.');
    }
    const box=select.getBoundingClientRect();
    if (box.width<2 || box.height<2 || box.left<0 || box.top<0 ||
        box.right>innerWidth || box.bottom>innerHeight) throw Error('Unexposed select.');
    for (const dx of [.1,.5,.9]) for (const dy of [.1,.5,.9]) {
      if(document.elementFromPoint(box.left+box.width*dx,box.top+box.height*dy)!==select)
        throw Error('Obstructed select.');
    }
    const options=[...select.options];
    if(options.length>512) throw Error('Unbounded select.');
    const hidden = e => {
      const style=getComputedStyle(e);
      return e.hidden || e.getAttribute('aria-hidden')?.toLowerCase()==='true' ||
        style.display==='none' || ['hidden','collapse'].includes(style.visibility) ||
        Number(style.opacity)===0 || style.contentVisibility==='hidden';
    };
    const records=options.map(o=>{
      const p=o.parentElement;
      if(!(o instanceof HTMLOptionElement) || o.closest('select')!==select ||
          !(p===select || p instanceof HTMLOptGroupElement && p.parentElement===select))
        throw Error('Unowned option.');
      if(typeof o.label!=='string' || o.label.length>512 || typeof o.value!=='string' || o.value.length>512)
        throw Error('Unbounded option.');
      return {label:o.label,value:o.value,disabled:o.disabled || (p!==select && p.disabled),
              hidden:Boolean(hidden(o) || (p!==select && hidden(p)))};
    });
    const nodes=[regions[0],select,...options], prior=globalThis[cfg.marker];
    if (cfg.initial) globalThis[cfg.marker]=nodes;
    return {jurisdiction:text(regions[0]),records,
            same_nodes:!!prior && prior.length===nodes.length && nodes.every((n,i)=>n===prior[i])};
  }
  const jurisdictions=visible(cfg.jurisdiction.selector), records=visible(cfg.records.selector);
  if (cfg.initial && (jurisdictions.length!==1 || !records.length || records.length>128)) return null;
  if (jurisdictions.length>1 || records.length>128) throw Error('Ambiguous or unbounded landing state.');
  if (jurisdictions.length!==1 || !records.length) return null;
  const nodes=[jurisdictions[0], ...records], prior=globalThis[cfg.marker];
  if (cfg.initial) globalThis[cfg.marker]=nodes;
  return {jurisdiction:text(jurisdictions[0]),records:records.map(text),
          same_nodes:!!prior && prior.length===nodes.length && nodes.every((n,i)=>n===prior[i])};
}"""


def _landing(cdp, outcome, marker, *, initial=False):
    # Read both selectors in the same isolated document evaluation. Page scripts cannot
    # substitute querySelectorAll, hide extra rows, or rewrite Chromium's innerText getter.
    import json
    frame = cdp.send("Page.getFrameTree")["frameTree"]["frame"]["id"]
    realm = cdp.send("Page.createIsolatedWorld",{"frameId":frame,"worldName":marker})
    result = cdp.send("Runtime.evaluate",{"contextId":realm["executionContextId"],
        "expression":"("+_LANDING+")("+json.dumps({"jurisdiction":{"selector":outcome["jurisdiction"]["selector"]},
            "records":{"selector":outcome["records"]["selector"], "kind":outcome["records"].get("kind")},
            "marker":marker,"initial":initial})+")",
        "returnByValue":True})
    if "exceptionDetails" in result:
        raise ValueError("The landing observations are invalid.")
    return result["result"].get("value")


def _verify_select_focus(cdp, page, selector, marker):
    """Require a real Tab path to the same visible select in this landing document."""
    import json

    frame = cdp.send("Page.getFrameTree")["frameTree"]["frame"]["id"]
    realm = cdp.send("Page.createIsolatedWorld", {"frameId":frame,"worldName":marker})["executionContextId"]

    def evaluate(expression, *, by_value=True):
        result = cdp.send("Runtime.evaluate", {"contextId":realm,"expression":expression,"returnByValue":by_value})
        if "exceptionDetails" in result:
            raise ValueError("The registered select changed during its keyboard observation.")
        return result["result"].get("value" if by_value else "objectId")

    key = json.dumps(marker+"Focus")
    query = json.dumps(selector)
    node = evaluate("document.querySelector("+query+")", by_value=False)
    if not node:
        raise ValueError("The registered select has no Chromium accessibility node.")
    backend = cdp.send("DOM.describeNode", {"objectId":node})["node"]["backendNodeId"]
    try:
        ax = cdp.send("Accessibility.getPartialAXTree", {"backendNodeId":backend,"fetchRelatives":False})["nodes"]
        match = [a for a in ax if a.get("backendDOMNodeId")==backend and not a.get("ignored")]
        if len(match)!=1 or match[0].get("role",{}).get("value") not in ("combobox","PopUpButton"):
            raise ValueError("The accessible role is not a native single select.")
        def check_painted_host():
            # Include intersections with small overlapping elements, as well as
            # the control interior. Chromium can also hit a pointer-events:none
            # overlay here; ordinary DOM hit testing intentionally skips those.
            points = evaluate("""(() => {
              const n=document.querySelector(SELECTOR), r=n.getBoundingClientRect();
              const nodes=document.getElementsByTagName('*'), coords=new Set();
              if(nodes.length>20000)throw Error('Unbounded landing DOM.');
              function point(x,y){coords.add(Math.floor(x)+','+Math.floor(y));}
              for(const x of [.1,.5,.9]) for(const y of [.1,.5,.9])
                point(r.left+r.width*x,r.top+r.height*y);
              for(const el of nodes){
                if(el.contains(n)||n.contains(el)||!el.checkVisibility({checkVisibilityCSS:true,checkOpacity:true}))continue;
                for(const b of el.getClientRects()){
                  const l=Math.max(r.left,b.left), t=Math.max(r.top,b.top);
                  const w=Math.min(r.right,b.right)-l,h=Math.min(r.bottom,b.bottom)-t;
                  if(w>0 && h>0)point(l+w/2,t+h/2);
                }
                if(coords.size>96)throw Error('Unbounded overlapping surface.');
              }
              return [...coords].map(c=>c.split(',').map(Number));
            })()""".replace("SELECTOR",query))
            for x,y in points:
                hit = cdp.send("DOM.getNodeForLocation", {"x":x,"y":y,"includeUserAgentShadowDOM":False,
                                                         "ignorePointerEventsNone":True})
                if hit.get("backendNodeId") != backend:
                    raise ValueError("The landing select has an obstructed painted surface.")

        check_painted_host()
        evaluate("(()=>{const n=document.querySelector("+query+"); const s={node:n,tabs:0,seen:new Set()};"
                 "s.listen=e=>{if(e.isTrusted && e.key==='Tab')s.tabs++};"
                 "document.addEventListener('keydown',s.listen,true); globalThis["+key+"]=s;})()")
        try:
            deadline = time.monotonic()+8
            for _ in range(514):
                page.keyboard.press("Tab")
                state = evaluate("(()=>{const s=globalThis["+key+"],n=document.activeElement;"
                    "if(s.node!==document.querySelector("+query+"))throw Error('Changed select');"
                    "if(n===s.node && document.hasFocus() && s.tabs>0)return 'reached';"
                    "if(s.seen.has(n))return 'cycle';s.seen.add(n);return 'next';})()")
                if state=="reached":
                    check_painted_host()
                    return True
                if state=="cycle" or time.monotonic()>deadline:
                    break
            raise ValueError("The landing select was not reachable using the keyboard.")
        finally:
            evaluate("(()=>{const s=globalThis["+key+"];if(s)document.removeEventListener('keydown',s.listen,true);"
                     "delete globalThis["+key+"]})()")
    finally:
        cdp.send("Runtime.releaseObject", {"objectId":node})


def capture(request, binding, side, control_id, outcome, page, trigger):
    start = page.url
    observed = []
    cdp = page.context.new_cdp_session(page)
    blocked = []
    marker = "gargliLanding" + secrets.token_hex(12)
    def guard(route):
        req=route.request
        if req.is_navigation_request() and req.frame==page.main_frame:
            try:
                location=_location(start,req.url,outcome,request["source_root"])
                # HTTP never sends fragments. A real deployed navigation must only
                # request the exact operator-approved document and query.
                if (side=="target" and "service_routes" in request
                        and (req.method!="GET" or location.split("#",1)[0]!=outcome["url"].split("#",1)[0])):
                    raise ValueError("Unreviewed document request.")
            except ValueError:
                blocked.append(True)
                route.abort()
                return
        route.fallback()
    page.route("**/*",guard)
    try:
        token = cdp.send("Page.getFrameTree")["frameTree"]["frame"]["loaderId"]
        def moved(frame):
            if frame == page.main_frame:
                observed.append(frame.url)
        page.on("framenavigated",moved)
        try:
            # A route-only pushState must not certify an already visible list
            # as a new view. Measure before the key, in the same isolated realm.
            initial = _landing(cdp,outcome,marker,initial=True) if outcome["mode"]=="spa" else None
            keys = trigger()
            deadline = time.monotonic()+2.5
            while not observed and not blocked and time.monotonic()<deadline:
                page.wait_for_timeout(25)
            if blocked:
                raise ValueError("An unreviewed document request was blocked before transmission.")
            if len(observed)>1 or len(page.frames)!=1:
                raise ValueError("Expected one reviewed navigation in the selected frame.")
            final = page.url
            loader = cdp.send("Page.getFrameTree")["frameTree"]["frame"]["loaderId"]
            mode = ("document" if token!=loader else "spa") if observed else "none"
            location = _location(start,final,outcome,request["source_root"])
            landing = None
            typed = outcome["records"].get("kind")=="select-options"
            expected = outcome["records"]["options" if typed else "values"]
            changed_view = mode=="document"
            if location==outcome["url"] and observed:
                deadline = time.monotonic()+2.5
                while True:
                    value = _landing(cdp,outcome,marker)
                    if value is not None:
                        landing = {"jurisdiction":_hash(value["jurisdiction"]),
                                   "records":[(inputs.digest(v) if typed else _hash(v)) for v in value["records"]]}
                        changed_view=(mode=="document" or initial is None or not value["same_nodes"]
                                      or initial["jurisdiction"]!=value["jurisdiction"] or initial["records"]!=value["records"])
                        if (value["jurisdiction"]==outcome["jurisdiction"]["text"]
                                and value["records"]==expected and changed_view):
                            break
                    if time.monotonic()>=deadline:
                        if landing is None:
                            raise ValueError("The registered destination did not expose its jurisdiction and record list.")
                        break
                    page.wait_for_timeout(35)
            if typed and landing is not None:
                landing["select_tab_reached"] = _verify_select_focus(cdp,page,outcome["records"]["selector"],marker)
            if (blocked or page.url!=final or len(observed)>1 or (observed and observed[0]!=final)
                    or (landing is not None and _landing(cdp,outcome,marker)!=value)):
                raise ValueError("The selected landing document changed during observation.")
            return {"kind":"navigation","input":keys,"mode":mode,"source_url_sha256":_hash(start),
                    "binding_sha256":inputs.digest([binding,side,control_id,outcome]),"changed_view":changed_view,
                    "capture_id":secrets.token_hex(32),
                    "landed_url_sha256":_hash(final),"landed_document_url_sha256":_hash(urldefrag(final).url),
                    "route_sha256":_hash(location),"landing":landing}
        finally:
            page.remove_listener("framenavigated",moved)
    finally:
        try:
            page.unroute("**/*",guard)
        finally:
            cdp.detach()


def verify(binding,side,control_id,outcome,proof):
    from .design_components import digest
    inputs.fields(proof, ("kind","binding_sha256","capture_id","input","mode","changed_view","source_url_sha256",
                          "landed_url_sha256","landed_document_url_sha256","route_sha256","landing"))
    if (proof["kind"]!="navigation" or binding is None or not digest(proof["capture_id"])
            or proof["binding_sha256"]!=inputs.digest([binding,side,control_id,outcome])
            or type(proof["changed_view"]) is not bool or proof["mode"] not in ("none","spa","document")
            or not all(digest(proof[k]) for k in ("source_url_sha256","landed_url_sha256","landed_document_url_sha256","route_sha256"))):
        raise ValueError("Incomplete navigation observation.")
    if proof["mode"]=="none" or outcome["mode"]!=proof["mode"] or proof["route_sha256"]!=_hash(outcome["url"]):
        return ["navigation_destination"]
    if proof["source_url_sha256"]==proof["landed_url_sha256"]:
        return ["navigation_destination"]
    if not proof["changed_view"]:
        return ["navigation_view_unchanged"]
    seen = proof["landing"]
    typed = outcome["records"].get("kind")=="select-options"
    fields = ("jurisdiction","records","select_tab_reached") if typed else ("jurisdiction","records")
    inputs.fields(seen,fields)
    if typed and seen["select_tab_reached"] is not True:
        raise ValueError("Missing keyboard evidence for the registered select.")
    low,high = (0,512) if typed else (1,128)
    if (not digest(seen["jurisdiction"]) or not isinstance(seen["records"],list) or not low<=len(seen["records"])<=high
            or not all(digest(v) for v in seen["records"])):
        raise ValueError("Incomplete landing-state proof.")
    errors = []
    if seen["jurisdiction"]!=_hash(outcome["jurisdiction"]["text"]):
        errors.append("navigation_jurisdiction")
    expected = ([inputs.digest(option) for option in outcome["records"]["options"]] if typed else
                [_hash(v) for v in outcome["records"]["values"]])
    if seen["records"]!=expected:
        errors.append("navigation_record_order")
    return errors
