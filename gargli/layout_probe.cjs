'use strict';
// Optional trusted-checker helper. No runtime dependency on Playwright in the Python server.
const {randomBytes} = require('node:crypto');
const matchKey = randomBytes(32).toString('hex');
const captures = new WeakMap();

// Executed in a Chromium isolated world so the implementation under review
// cannot replace DOM methods or read the transient matching key from this code.
async function measure(key) {
  const width = innerWidth, height = innerHeight;
  const records = [];
  const byElement = new Map();
  const pending = new Map();
  const tags = new Set('body main section article aside header footer nav dialog div span p h1 h2 h3 h4 h5 h6 label form fieldset legend button input textarea select output table caption thead tbody tfoot tr td th ul ol li a img svg i b strong small time dl dt dd'.split(' '));
  const omitted = new Set('script style noscript template head iframe object embed canvas video audio textarea'.split(' '));
  const alignments = new Set('center start end stretch baseline space-between space-around space-evenly'.split(' '));
  const encoder = new TextEncoder();
  const secret = await crypto.subtle.importKey('raw', encoder.encode(key), {name:'HMAC', hash:'SHA-256'}, false, ['sign']);
  const digest = text => {
    if (!text) return null;
    if (!pending.has(text)) pending.set(text, crypto.subtle.sign('HMAC', secret, encoder.encode(text)).then(bytes =>
      Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, '0')).join('')));
    return pending.get(text);
  };
  function align(value) {
    const name = value.replace(/^flex-/, '');
    return alignments.has(name) ? name : 'other';
  }
  function display(value) {
    if (value.includes('flex')) return 'flex';
    if (value.includes('grid')) return 'grid';
    if (value.includes('table')) return 'table';
    if (value.startsWith('inline')) return 'inline';
    return value === 'block' || value === 'flow-root' ? 'block' : 'other';
  }
  function declaredWidth(el) {
    const length = el.computedStyleMap?.().get('width');
    if (length?.unit === 'px') return length.value;
    // SVG presentation lengths resolve em/px against this element's actual
    // user coordinate system. For nested viewBoxes user units can differ from CSS pixels.
    if (el.localName === 'svg' && !el.ownerSVGElement && el.hasAttribute('width') &&
        /^(?:\d+(?:\.\d+)?|\.\d+)(?:px|em)?$/.test(el.getAttribute('width'))) {
      return el.width.baseVal.value;
    }
    return null;
  }
  function numeric(value) {
    if (value.includes('tabular-nums')) return 'tabular';
    if (value.includes('proportional-nums')) return 'proportional';
    return value === 'normal' ? 'normal' : 'other';
  }
  function up(el) {
    while (el && !el.nextElementSibling) el = el.parentElement;
    return el?.nextElementSibling ?? null;
  }

  let el = document.body, visited = 0;
  while (el && visited < 1200) {
    visited++;
    const tag = el.localName;
    if (omitted.has(tag) || el.isContentEditable) { el = up(el); continue; }
    const style = getComputedStyle(el);
    if (style.display === 'none' || Number(style.opacity) === 0) { el = up(el); continue; }
    const rect = el.getBoundingClientRect();
    const box = [rect.x, rect.y, rect.width, rect.height];
    if (rect.width > 0 && rect.height > 0 && style.visibility === 'visible'
        && box.every(v => Number.isFinite(v) && Math.abs(v) <= 1e6)) {
      const text = [], ys = new Set();
      let textLength = 0, textComplete = true;
      for (let child = el.firstChild, n = 0; child; child = child.nextSibling) {
        if (++n > 128) { textComplete = false; break; }
        if (child.nodeType !== Node.TEXT_NODE) continue;
        if (child.length > 1024 || textLength + child.length > 1024) { textComplete = false; break; }
        textLength += child.length;
        if (!child.data.trim()) continue;
        text.push(child.data);
        const range = document.createRange();
        range.selectNodeContents(child);
        const fragments = range.getClientRects();
        if (fragments.length > 256) { textComplete = false; break; }
        for (const fragment of fragments) {
          if (fragment.width > 0 && fragment.height > 0) ys.add(Math.round(fragment.top * 2));
        }
      }
      const local = textComplete ? text.join(' ').trim().replace(/\s+/gu, ' ') : '';
      const flex = display(style.display) === 'flex';
      // Visibility describes this box's intersection with the viewport. It
      // cannot establish that the node is painted, unclipped or unoccluded.
      const noIntersection = rect.right <= 0 || rect.left >= width || rect.bottom <= 0 || rect.top >= height;
      const inside = rect.left >= 0 && rect.top >= 0 && rect.right <= width && rect.bottom <= height;
      let hit = false;
      if (!noIntersection) {
        const x = (Math.max(0,rect.left) + Math.min(width,rect.right))/2;
        const y = (Math.max(0,rect.top) + Math.min(height,rect.bottom))/2;
        hit = el.contains(document.elementFromPoint(x,y));
      }
      const size = declaredWidth(el), shrink = Number(style.flexShrink);
      let par = el.parentElement;
      while (par && !byElement.has(par)) par = par.parentElement;
      const parent = par ? byElement.get(par) : null;
      // A repeated label can be unique *within* a modal but also occur in the
      // page obscured by it. Never join such anchors across viewport layers.
      const layer = (parent !== null && records[parent].layer) || (style.position === 'fixed'
        && rect.left <= 0 && rect.top <= 0 && rect.right >= width && rect.bottom >= height);
      const data = {box, visibility:noIntersection ? 'outside' : inside ? 'inside' : 'partial',
        lines:textComplete && ys.size && ys.size <= 256 ? ys.size : null, display:display(style.display),
        align:align(style.alignItems), justify:align(style.justifyContent), direction:flex ? style.flexDirection : 'none',
        shrink:Number.isFinite(shrink) && shrink >= 0 && shrink <= 1024 ? shrink : null,
        declared_width:size !== null && Number.isFinite(size) && size >= 0 && size <= 1e6 ? size : null,
        numeric:numeric(style.fontVariantNumeric)};
      byElement.set(el, records.length);
      records.push({tag:tags.has(tag) ? tag : 'other', parent, layer, hit, direct:!!par && el.parentElement === par,
        text:digest(local), hasDigits:/\p{Nd}/u.test(local), data});
    }
    el = tag !== 'svg' && el.firstElementChild ? el.firstElementChild : up(el);
  }
  await Promise.all(records.map(async r => { r.text = await r.text; }));
  return {viewport:{width,height}, dpr:devicePixelRatio, scroll:[scrollX,scrollY], records, incomplete:!!el};
}

async function captureLayout(page) {
  const session = await page.context().newCDPSession(page);
  try {
    const {frameTree} = await session.send('Page.getFrameTree');
    const {executionContextId} = await session.send('Page.createIsolatedWorld', {
      frameId:frameTree.frame.id, worldName:'gargli-layout-measurement',
    });
    const result = await session.send('Runtime.evaluate', {
      expression:'(' + measure.toString() + ')(' + JSON.stringify(matchKey) + ')',
      contextId:executionContextId, returnByValue:true, awaitPromise:true, timeout:3000,
    });
    if (result.exceptionDetails || !result.result.value) return null;
    const token = Object.freeze({});
    captures.set(token, result.result.value);
    return token;
  } finally {
    await session.detach();
  }
}

const containers = new Set(['div','main','section','article','aside','header','footer','dialog','form','fieldset']);
function family(node) { return containers.has(node.tag) ? 'container' : node.tag; }
function indexKeys(nodes, key) {
  const index = new Map();
  nodes.forEach((node, i) => {
    const value = key(node, i);
    if (value == null) return;
    if (!index.has(value)) index.set(value, []);
    index.get(value).push(i);
  });
  return index;
}

function matchNodes(old, now) {
  const pairs = new Map(), used = new Set(), uncertain = new Set();
  function pair(r, c, method) {
    if (pairs.has(r) || used.has(c)) return;
    pairs.set(r, {r,c,method}); used.add(c);
  }
  function join(a, b, method) {
    for (const [k, ids] of a) {
      const peers = b.get(k);
      if (!peers) continue;
      if (ids.length === 1 && peers.length === 1) pair(ids[0], peers[0], method);
      else ids.forEach(id => uncertain.add(id));
    }
  }
  const key = n => n.text && [n.layer,family(n),n.text].join(':');
  join(indexKeys(old,key), indexKeys(now,key),'semantic');
  // Containers can have different wrapper tags in independent implementations.
  // Match them through the *same set* of at least two unique descendant anchors.
  const refs = old.map(() => []), curs = now.map(() => []);
  for (const [id, p] of pairs) {
    for (let i=old[p.r].parent; i!==null; i=old[i].parent) refs[i].push(id);
    for (let i=now[p.c].parent; i!==null; i=now[i].parent) curs[i].push(id);
  }
  function group(n, anchors) {
    if (anchors.length < 2) return null;
    const layout = n.data;
    return [n.layer, family(n), layout.display, layout.direction, layout.align, layout.justify, ...anchors].join(':');
  }
  join(indexKeys(old,(n,i) => group(n,refs[i])), indexKeys(now,(n,i) => group(n,curs[i])), 'structure');
  // An anonymous graphic is matchable inside corresponding parents when each
  // has exactly one direct child of that type. Never choose among duplicates by index.
  const children = seq => seq.reduce((b,n,i) => {
    if (n.parent !== null && n.direct) b[n.parent].push(i);
    return b;
  }, seq.map(() => []));
  const a = children(old), b = children(now);
  for (const {r,c} of pairs.values()) {
    const slot = (nodes, ids) => {
      const m = new Map();
      for (const i of ids) {
        const n = nodes[i];
        if (n.tag === 'other') continue;
        // Text disagreement is not an identity. A shape-only unnamed container
        // could be a different panel, so require descendant anchors as well.
        const descendants = nodes===old ? refs[i] : curs[i];
        if (!n.text && !descendants.length && !['svg','img'].includes(n.tag)) continue;
        const kind = descendants.length >= 2 ? family(n) : n.tag;
        const k = [n.layer,kind,n.text || '',...descendants].join(':');
        if (!m.has(k)) m.set(k, []);
        m.get(k).push(i);
      }
      return m;
    };
    join(slot(old,a[r]),slot(now,b[c]),'structure');
  }
  for (const id of pairs.keys()) uncertain.delete(id);
  return {pairs, ambiguous:uncertain.size};
}

function rankNodes(old, now, pairs) {
  const lanes = Array.from({length:6}, () => []);
  const close = (a,b) => Math.abs(a-b) < 0.6;
  for (const p of pairs.values()) {
    const ref=old[p.r], cur=now[p.c], a=ref.data, b=cur.data;
    const [x,y,w,h]=a.box.map((v,i) => b.box[i]-v);
    if (a.shrink !== b.shrink && Math.abs(w) >= 0.5 && cur.parent !== null && ref.parent !== null &&
        now[cur.parent].data.display === 'flex' && old[ref.parent].data.display === 'flex')
      lanes[0].push([Math.abs(w),p]);
    if (a.lines !== null && b.lines !== null && a.lines !== b.lines)
      lanes[1].push([Math.abs(a.lines-b.lines),p]);
    const parent=pairs.get(ref.parent);
    if (parent && parent.c === cur.parent && cur.direct && ref.direct) {
      const center = d => d.display==='flex' && (d.direction.startsWith('row') ? d.align : d.justify)==='center';
      const ra=old[parent.r].data, cb=now[parent.c].data;
      if (center(ra) && center(cb) && Math.abs(h)>=1 && close(ra.box[3],cb.box[3])
          && close(y-(cb.box[1]-ra.box[1]), -h/2)) lanes[2].push([Math.abs(h),p]);
    }
    if (ref.hasDigits && cur.hasDigits && a.numeric!==b.numeric)
      lanes[3].push([cur.hit && ref.hit ? 3 : b.visibility === 'outside' ? 1 : 2,p]);
    if (Math.abs(x)+Math.abs(y) >= 0.5 && b.visibility!=='outside') {
      const priority = ['table','form','dialog'].includes(cur.tag) ? 3 : ['section','main'].includes(cur.tag) ? 2 : 1;
      lanes[4].push([priority + (cur.hit && ref.hit ? 4 : 0),p]);
    }
    if (Math.abs(w)+Math.abs(h)>=0.5) lanes[5].push([Math.abs(w)+Math.abs(h),p]);
  }
  for (const [i,lane] of lanes.entries()) {
    lane.sort(([a,p],[b,q]) => b-a || p.r-q.r);
    // Repeated cells often share the exact same measured change. One
    // representative allows other contributors onto the limited evidence list.
    const seen = new Set();
    lanes[i] = lane.filter(([score,p]) => {
      if (i === 3 && score < lane[0][0]) return false;
      const a = old[p.r], b = now[p.c];
      const key = [b.tag,b.layer,a.data.lines,b.data.lines,a.data.shrink,b.data.shrink,
        a.data.numeric,b.data.numeric,...b.data.box.map((value,k)=>Math.round(value-a.data.box[k]))].join(':');
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  }
  const pick = new Set();
  function add(p) {
    if (pick.size < 16) pick.add(p.r);
  }
  // Round robin keeps the geometry chain, text wrapping, type variation and
  // visible displacement all represented in a bounded report.
  for (let i=0; i<16 && pick.size<16; i++) {
    for (const lane of lanes) {
      if (!lane[i] || pick.size>=16) continue;
      const p=lane[i][1];
      add(p);
      const parent = pairs.get(old[p.r].parent);
      if (parent && parent.c===now[p.c].parent) add(parent);
    }
  }
  return [...pick].sort((a,b)=>a-b);
}

function compareLayout(reference, current, context) {
  const a = captures.get(reference), b = captures.get(current);
  if (!a || !b || a.incomplete || b.incomplete || a.dpr!==b.dpr ||
      a.viewport.width!==b.viewport.width || a.viewport.height!==b.viewport.height ||
      a.scroll.some((v,i)=>v!==b.scroll[i])) return null;
  const {case_id,state_sha256,basis_sha256,reference_sha256,current_sha256} = context;
  if (typeof case_id!=='string' || !case_id || case_id.length > 256 || [...case_id].length > 128 ||
      case_id.trim() !== case_id || /[\p{C}\p{Z}]/u.test(case_id.replaceAll(' ','')) ||
      ![state_sha256,basis_sha256,reference_sha256,current_sha256].every(d=>typeof d==='string' && /^[a-f0-9]{64}$/.test(d))) return null;
  const {pairs,ambiguous} = matchNodes(a.records,b.records);
  const selected = rankNodes(a.records,b.records,pairs);
  const ids = new Map(selected.map((r,i)=>[r,'n'+i]));
  const nodes = selected.map(r => {
    const p = pairs.get(r), ref=a.records[r], cur=b.records[p.c];
    const parents = new Set();
    for (let i=cur.parent;i!==null;i=b.records[i].parent) parents.add(i);
    let ancestor=ref.parent;
    while (ancestor!==null && !(ids.has(ancestor) && parents.has(pairs.get(ancestor).c))) ancestor=a.records[ancestor].parent;
    return {id:ids.get(r), parent:ids.get(ancestor) ?? null,
      direct:ancestor!==null && ref.direct && cur.direct && ancestor===ref.parent && pairs.get(ancestor).c===cur.parent,
      tag:cur.tag, match:p.method, reference:ref.data, current:cur.data};
  });
  return {version:1,case_id,state_sha256,basis_sha256,reference_sha256,current_sha256,viewport:a.viewport,
    matched:pairs.size, ambiguous,truncated:pairs.size>nodes.length,nodes};
}

module.exports = {captureLayout, compareLayout};
