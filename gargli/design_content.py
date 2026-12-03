"""Observe a reviewed business surface without reflowing its host's layout."""

import base64
import math
import struct

from . import png


class SurfaceUnavailable(ValueError):
    """The complete retained scene could not be isolated at its actual coordinates."""


# The DOM is evidence. Do not accept app-supplied geometry or let an unreviewed
# sibling disappear from the mandatory full-content case by selecting a child.
_PROBE = r"""(region, {selector, kept, removed, whole, checkCoverage}) => {
  const roots = Array.from(document.querySelectorAll(selector));
  if (roots.length !== 1) return {issue: 'business root missing or ambiguous'};
  const root = roots[0];
  const visible = node => node.getClientRects().length &&
      node.checkVisibility({opacityProperty:true, visibilityProperty:true});
  if (!visible(root)) return {issue: 'business root is not visible'};
  const rect = e => {
    const {x,y,width,height} = e.getBoundingClientRect();
    return {x,y,width,height};
  };
  const shells = [];
  const presence = Object.create(null);
  for (const item of kept) {
    const matches = Array.from(document.querySelectorAll(item.selector));
    const n = matches.filter(visible).length;
    if (checkCoverage && (item.absent ? matches.length !== 0 : n === 0 || n > 64))
      return {issue:'host presence does not match the reviewed scope: '+item.id};
    presence[item.id] = n;
    shells.push(...matches);
  }
  const portal = region.closest('dialog[open], [role="dialog"], [role="alertdialog"]');
  if (whole ? root !== region : !root.contains(region) && !portal)
    return {issue: 'measured area is outside the business root'};
  if (shells.some(s => s.contains(root) || s.contains(region) ||
        (root.contains(s) && visible(s))))
    return {issue: 'retained business surface and excluded host have overlapping ownership'};
  if (checkCoverage) {
    const ignored = new Set([...shells, ...removed.flatMap(s => Array.from(document.querySelectorAll(s)))]);
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT, {
      acceptNode(node) {
        if (node === root || ignored.has(node) || (portal && node === portal)) return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      }
    });
    // The tree walk does not offer its start element to the filter.
    if (root !== document.body && root !== document.documentElement) {
      let visited=0;
      const outsideContent = node => {
        if (!visible(node)) return false;
        if (Array.from(node.childNodes).some(n => n.nodeType === Node.TEXT_NODE && n.textContent.trim()))
          return true;
        if (node.contains(root) || (portal && node.contains(portal))) return false;
        if (node.matches('img,svg,canvas,iframe,object,embed,video,audio,button,input,select,textarea,a[href],[tabindex],[contenteditable="true"]'))
          return true;
        const s=getComputedStyle(node);
        if (!node.getBoundingClientRect().width || !node.getBoundingClientRect().height) return false;
        return s.backgroundImage !== 'none' || s.backgroundColor !== 'rgba(0, 0, 0, 0)' ||
          s.boxShadow !== 'none' || ['top','right','bottom','left'].some(edge =>
            parseFloat(s.getPropertyValue('border-'+edge+'-width')) > 0) ||
          ['::before','::after'].some(p => !['none','normal','""'].includes(getComputedStyle(node,p).content));
      };
      if (outsideContent(document.body)) return {issue:'visible content outside the business root'};
      while (walker.nextNode()) {
        if (++visited > 20000) return {issue:'exterior DOM exceeds the observation limit'};
        if (outsideContent(walker.currentNode)) return {issue:'visible content outside the business root'};
      }
    }
  }
  const box = rect(region);
  if (whole && (region.scrollWidth > Math.ceil(box.width) ||
                region.scrollHeight > Math.ceil(box.height)))
    return {issue:'business content extends beyond its full capture rectangle'};
  let sampled = 0, shellNodes = 0;
  if (checkCoverage) for (const outer of shells) {
    // Descendants (such as a flyout) can paint or intercept input beyond the shell box.
    for (const s of [outer, ...outer.querySelectorAll('*')]) {
      if (++shellNodes > 20000) return {issue:'host DOM exceeds the observation limit'};
      const b = rect(s);
      const x0 = Math.max(box.x, b.x), y0 = Math.max(box.y, b.y);
      const x1 = Math.min(box.x+box.width,b.x+b.width), y1 = Math.min(box.y+box.height,b.y+b.height);
      if (x0 >= x1 || y0 >= y1 || getComputedStyle(s).visibility !== 'visible') continue;
      if (getComputedStyle(s).pointerEvents === 'none') continue;
      if (x0 < 0 || y0 < 0 || x1 > innerWidth || y1 > innerHeight)
        return {issue:'potential host occlusion extends outside the hit-testable viewport'};
      // Test every covered CSS pixel centre, including thin slivers. A transparent
      // shell can intercept real input even when a paint-only A/B is identical.
      for (let y=Math.floor(y0); y<Math.ceil(y1); y++) {
        for (let x=Math.floor(x0); x<Math.ceil(x1); x++) {
          if (++sampled > 150000) return {issue:'host overlap exceeds the hit-test limit'};
          const px=(Math.max(x,x0)+Math.min(x+1,x1))/2;
          const py=(Math.max(y,y0)+Math.min(y+1,y1))/2;
          const hit=document.elementFromPoint(px,py);
          if (!hit || outer.contains(hit)) return {issue:'host intercepts input in the retained area'};
        }
      }
    }
  }
  const documentEdge = (axis, scroll, size) => Math.max(document.documentElement[size],
    document.documentElement.getBoundingClientRect()[axis]+scroll,
    document.body.getBoundingClientRect()[axis]+scroll);
  return {root:rect(root), region:box, scroll:{x:scrollX,y:scrollY},
          viewport:[innerWidth,innerHeight,devicePixelRatio,visualViewport.scale],
          document:[documentEdge('right',scrollX,'scrollWidth'), documentEdge('bottom',scrollY,'scrollHeight')],
          presence};
}"""


def _same_pixels(first, second, width, height):
    if first == second:
        return True
    dims = {"width": width, "height": height}
    a, b = (png.parse(data, dims) for data in (first, second))
    return all(left == right for left, right in zip(a.rgba_rows(), b.rgba_rows(), strict=True))


def capture(page, region, case, side, preserved, removed, is_whole, *, max_pixels, max_asset):
    """Capture the complete document-space rectangle without scrolling or resizing."""
    spec = case['content_surface']
    absent = set(spec.get('absent_regions', {}).get(side, ()))
    if [r.get('region_id') for r in preserved] != spec['preserve_regions']:
        # The manifest can order IDs differently from the region catalogue.
        by_id = {r.get('region_id'):r for r in preserved}
        if len(by_id) != len(preserved) or set(by_id) != set(spec['preserve_regions']):
            raise SurfaceUnavailable('missing or ambiguous reviewed host mapping')
        preserved = [by_id[k] for k in spec['preserve_regions']]
    hosts = [dict(id=r['region_id'], selector=r[side+'_selector'], absent=r['region_id'] in absent)
             for r in preserved]
    options = dict(selector=spec[side + '_selector'], kept=hosts, removed=removed,
                   whole=is_whole, checkCoverage=True)

    def state():
        result = region.evaluate(_PROBE, options)
        if 'issue' in result:
            raise SurfaceUnavailable(result['issue'])
        return result

    before = state()
    view = case['viewport']
    if before['viewport'] != [view['width'], view['height'], 1, 1]:
        raise SurfaceUnavailable('browser viewport, zoom or device scale changed')
    b, scroll = before['region'], before['scroll']
    left, top = b['x'] + scroll['x'], b['y'] + scroll['y']
    x, y = math.floor(left), math.floor(top)
    w, h = math.ceil(left + b['width']) - x, math.ceil(top + b['height']) - y
    doc_w, doc_h = before['document']
    if (min(x,y) < 0 or min(w,h) <= 0 or max(w,h) > 8192 or w*h > max_pixels
            or x+w > math.ceil(doc_w) or y+h > math.ceil(doc_h)):
        raise SurfaceUnavailable('the full business capture rectangle is outside document or size bounds')
    clip = dict(x=x, y=y, width=w, height=h)
    session = page.context.new_cdp_session(page)
    try:
        def screenshot():
            reply = session.send('Page.captureScreenshot', {
                'format':'png', 'fromSurface':True, 'captureBeyondViewport':True,
                'clip':dict(clip, scale=1)})
            encoded = reply['data']
            if len(encoded) > 4 * ((max_asset + 2) // 3):
                raise SurfaceUnavailable('content screenshot exceeds the byte limit')
            data = base64.b64decode(encoded, validate=True)
            if len(data) < 24 or len(data) > max_asset or struct.unpack_from('>II',data,16) != (w,h):
                raise SurfaceUnavailable('PNG does not cover the complete business surface')
            return data

        data = screenshot()
        if any(before['presence'].values()):
            # Even disjoint boxes can cast shadows into the retained surface.
            # Only identical full crops with/without its paint prove no shell
            # contributed pixels. Opacity preserves geometry; restore in finally.
            sheet = page.evaluate_handle("""selectors => {
              const sheet = new CSSStyleSheet();
              for (const s of selectors) sheet.insertRule(':is('+s+'){opacity:0!important}');
              document.adoptedStyleSheets=[...document.adoptedStyleSheets,sheet];
              return sheet;
            }""", [h["selector"] for h in hosts])
            try:
                probe = screenshot()
                hidden = region.evaluate(_PROBE, dict(options, checkCoverage=False))
                if ('issue' in hidden or
                        any(hidden[k] != before[k] for k in ('root','region','scroll','viewport','document')) or
                        any(hidden['presence'].values()) or not _same_pixels(data, probe, w, h)):
                    raise SurfaceUnavailable('excluded host overlapped or affected the measured business surface')
            finally:
                try:
                    page.evaluate("s => {document.adoptedStyleSheets=document.adoptedStyleSheets.filter(x=>x!==s)}", sheet)
                finally:
                    sheet.dispose()
        if state() != before:
            raise SurfaceUnavailable('business surface moved or changed scope during capture')
    finally:
        session.detach()
    evidence = {k: before[k] for k in ('root','region','scroll')}
    evidence.update(clip=clip, whole_surface=is_whole, preserve_regions=list(spec['preserve_regions']),
                    shell_presence=before['presence'])
    return data, evidence
