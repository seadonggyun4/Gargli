/* Private handles in a disposable, network-blocked Chromium context. No page API or site selectors. */
(root, {side, widgetSelector, wanted, limit, binding}) => {
  const count = COUNT_EVIDENCE(root, binding, side);
  const clean = value => value.replace(/\s+/gu, ' ').trim();
  const inside = [...root.querySelectorAll('*')];
  if (inside.length > 20000) throw Error('DOM budget');
  const visible = e => e.checkVisibility({checkVisibilityCSS:true, checkOpacity:true}) &&
    e.getClientRects().length && e.getBoundingClientRect().width && e.getBoundingClientRect().height;
  const coordinates = e => {
    const b = e.getBoundingClientRect(), r = root.getBoundingClientRect();
    return [b.x-r.x, b.y-r.y, b.width, b.height];
  };
  const eligible = e => !e.closest('[inert],[aria-hidden="true" i],[aria-disabled="true" i]') &&
    !e.matches(':disabled') && !e.querySelector(widgetSelector) &&
    !e.parentElement?.closest(widgetSelector) && !e.isContentEditable;
  // Chromium can include CSS generated text in a widget's accessible name.
  const withPseudo = node => {
    const pseudo = key => {
      const css = getComputedStyle(node,key).content;
      if (!css || ['none','normal'].includes(css)) return '';
      return /^"[^"\\]*"$/.test(css) ? css.slice(1,-1) : '\uFFFD';
    };
    const parts = [...node.childNodes].map(n => n.nodeType === 3 ? n.textContent : n.nodeType === 1 && visible(n) ? withPseudo(n) : '');
    return clean([pseudo('::before'), ...parts, pseudo('::after')].join(' '));
  };
  const nodes = [], data = [], parents = new Map();
  const isToggle = e => e.matches('button,[role="button" i]') &&
    ['true','false'].includes(e.getAttribute('aria-pressed')) && e.tabIndex === 0 &&
    !e.hasAttribute('aria-labelledby') && !e.matches('a[href],button[type="reset"]') &&
    (!e.form || e.type === 'button');
  let slot = 0;
  for (const e of inside) {
    const isWidget = e.matches(widgetSelector);
    if (isWidget && !visible(e)) continue;
    const before = slot;
    if (isWidget) slot++;
    if (side === 'target') {
      if (!isWidget || !isToggle(e)) continue;
    } else if (isWidget || !e.matches('span,div,a:not([href]),li') || e.hasAttribute('role') || !visible(e)) continue;
    if (!eligible(e)) continue;
    const box = coordinates(e);
    if (wanted && !wanted.some(b => box.every((v,i) => Math.abs(v-b[i]) <= 1))) continue;
    const text = clean(e.innerText || '');
    if (!text || text.length > 512) continue;
    if (!parents.has(e.parentElement)) parents.set(e.parentElement, parents.size);
    data.push({index:nodes.length, slot:before, parent:parents.get(e.parentElement), label:e.getAttribute('aria-label'), text, full:withPseudo(e), bound:count.label(e), box});
    nodes.push(e);
    if (nodes.length > limit) throw Error('candidate budget');
  }
  const safeURL = location.href;
  const style = e => {
    const s = getComputedStyle(e);
    return [s.backgroundColor,s.color,s.fontWeight,s.borderTopColor,s.boxShadow];
  };
  const state = indices => {
    const peers = indices.map(i=>nodes[i]);
    if (location.href !== safeURL || !root.isConnected || peers.some(e=>!root.contains(e) || !visible(e) || !eligible(e)))
      throw Error('scene changed');
    for (const i of indices) {
      const e = nodes[i], initial = data[i];
      if (side === 'target' && !isToggle(e) || clean(e.innerText || '') !== initial.text ||
          e.getAttribute('aria-label') !== initial.label || count.label(e) !== initial.bound)
        throw Error('unstable toggle');
    }
    // Compare changes in rendered business results, independently of their DOM ids/classes.
    const outputSelector = 'tr,li,output,[aria-live]:not([aria-live="off"]),[role="tabpanel"],[role="status"],[role="dialog"]';
    const outputs = root.querySelectorAll(outputSelector);
    if (outputs.length > 500) throw Error('result budget');
    const rows = [];
    let bytes = 0;
    for (const e of outputs) {
      if (!visible(e) || peers.some(p=>p.contains(e) || e.contains(p))) continue;
      const text = clean(e.innerText || '');
      if (text) { rows.push(text); bytes += text.length; }
    }
    // Textual results do not have to use table or ARIA markup. Keep direct rendered
    // text outside sampled result elements and controls in the same bounded comparison.
    const other = root.querySelectorAll('p,span,div,section,article,h1,h2,h3,h4,dd,dt,strong,b');
    if (other.length > 3000) throw Error('result DOM budget');
    for (const e of other) {
      if (e.closest(outputSelector) || e.closest(widgetSelector) || peers.some(p=>p.contains(e))) continue;
      const direct = clean([...e.childNodes].filter(n=>n.nodeType===3).map(n=>n.textContent).join(' '));
      if (direct && visible(e)) { rows.push(direct); bytes += direct.length; }
    }
    if (bytes > 100000) throw Error('result text budget');
    return {styles:peers.map(style), classes:peers.map(e=>Array.from(e.classList)),
      pressed:peers.map(e=>e.getAttribute('aria-pressed')), rows};
  };
  const point = i => {
    const e=nodes[i];
    if (location.href !== safeURL || !root.contains(e) || !visible(e) || !eligible(e)) throw Error('changed target');
    e.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
    const b=e.getBoundingClientRect(), x=(b.left+b.right)/2, y=(b.top+b.bottom)/2;
    if (!e.contains(document.elementFromPoint(x,y))) throw Error('occluded target');
    return {x,y};
  };
  const boundCount = binding ? [...root.querySelectorAll(binding.buttons)].filter(visible).length : 0;
  return {data,state,point,boundCount, checked:i=>count.verify(nodes[i]), focus:i=>{ nodes[i].focus({preventScroll:true}); return document.activeElement===nodes[i]; },
    settle: async () => {
      if (root.contains(document.activeElement)) document.activeElement.blur();
      await new Promise(resolve=>setTimeout(resolve,16));
    }};
}
