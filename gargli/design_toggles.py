"""Prove local pointer-to-keyboard toggle promotions on independently rendered scenes."""
from collections import Counter, defaultdict
from pathlib import Path
import json
import time

from . import design_controls

_LIMIT = 24
_PROBE = Path(__file__).with_name('design_toggle_probe.js').read_text(encoding='utf8')


class _NotProved(Exception):
    """A public, value-free diagnostic. The original strict comparator still applies."""


def _script(binding):
    if not binding:
        count = '() => ({label:()=>null,verify:()=>null})'
    else:
        count = Path(__file__).with_name('design_count_probe.js').read_text(encoding='utf8')
    return _PROBE.replace('COUNT_EVIDENCE(', '(' + count + ')(', 1)


class _Scene:
    def __init__(self, region, selector, side, wanted, binding):
        self.page = region.page
        # The product may define its own JavaScript globals and DOM prototypes.
        # Read the shared DOM using browser primitives in a separate execution world.
        self.session = self.page.context.new_cdp_session(self.page)
        frame = self.session.send('Page.getFrameTree')['frameTree']['frame']['id']
        realm = self.session.send('Page.createIsolatedWorld', {'frameId': frame, 'worldName': 'Gargli control observation'})
        options = {'side': side, 'widgetSelector': design_controls._SELECTOR, 'limit': _LIMIT,
                   'wanted': wanted, 'binding': binding}
        expression = """(() => {
            const visible = [...document.querySelectorAll(%s)].filter(e => e.getClientRects().length &&
                e.checkVisibility({checkVisibilityCSS:true, checkOpacity:true}));
            if (visible.length !== 1) throw Error('ambiguous region');
            return (%s)(visible[0], %s);
        })()""" % (json.dumps(selector), _script(binding), json.dumps(options))
        creation = self.session.send('Runtime.evaluate', {'expression': expression, 'contextId': realm['executionContextId']})
        if 'exceptionDetails' in creation or 'objectId' not in creation['result']:
            raise ValueError('Toggle probe unavailable')
        self.object_id = creation['result']['objectId']
        self.data = self.evaluate('h=>h.data')
        self.bound_count = self.evaluate('h=>h.boundCount')

    def evaluate(self, operation, value=None):
        result = self.session.send('Runtime.callFunctionOn', {
            'objectId': self.object_id, 'functionDeclaration': 'function(v){ return (' + operation + ')(this,v); }',
            'arguments': [{'value': value}], 'returnByValue': True, 'awaitPromise': True})
        if 'exceptionDetails' in result:
            raise ValueError('Toggle observation unavailable')
        return result['result'].get('value')

    def state(self, indices):
        return self.evaluate('(h, indices)=>h.state(indices)', indices)

    def count(self, index):
        return self.evaluate('(h,i)=>h.checked(i)', index)

    def activate(self, index, mode):
        point = self.evaluate('(h,i)=>h.point(i)', index)
        if mode == 'pointer':
            self.page.mouse.click(point['x'], point['y'])
        else:
            if not self.evaluate('(h,i)=>h.focus(i)', index):
                raise _NotProved('keyboard_focus')
            self.page.keyboard.press(mode)
        self.page.mouse.move(-2, -2)
        self.evaluate('h=>h.settle()')


def _row_delta(before, after):
    first, second = Counter(before), Counter(after)
    if before == after:
        return (), (), False
    def ordered_part(values, counts):
        remaining = counts.copy()
        rows = []
        for value in values:
            if remaining[value]:
                rows.append(value)
                remaining[value] -= 1
        return tuple(rows)
    common = first & second
    retained_before = ordered_part(before, common)
    retained_after = ordered_part(after, common)
    # A reorder of common rows is observable even when membership does not change.
    order = (retained_before, retained_after) if retained_before != retained_after else False
    return ordered_part(before, first-second), ordered_part(after, second-first), order


def _observed_transition(ref, new_ref, target, new_target, pos):
    if (ref['rows'] == target['rows'] and new_ref['rows'] != new_target['rows'] or
            _row_delta(ref['rows'], new_ref['rows']) != _row_delta(target['rows'], new_target['rows'])):
        raise _NotProved('filtered_results')
    indicators = []
    for i, (before, after) in enumerate(zip(ref['styles'], new_ref['styles'], strict=True)):
        if before != target['styles'][i] or after != new_target['styles'][i]:
            raise _NotProved('selection_appearance')
        old, new = target['pressed'][i], new_target['pressed'][i]
        if (before != after) != (old != new):
            raise _NotProved('pressed_state')
        if before != after:
            # A reference may have no AX state. Use a reversible addition or removal of
            # a selection decoration on that same peer, never the spelling of a class.
            added = set(new_ref['classes'][i]) - set(ref['classes'][i])
            removed = set(ref['classes'][i]) - set(new_ref['classes'][i])
            indicators.append(added if new == 'true' else removed)
    if len(indicators) > 1 and new_target['pressed'][pos] != 'true':
        raise _NotProved('pressed_state')
    if indicators and not set.intersection(*indicators):
        raise _NotProved('pressed_state')
    return ref['styles'][pos] != new_ref['styles'][pos]


def _exercise(group, ref, target, deadline, clean):
    left = [a['index'] for a, _ in group]
    right = [b['index'] for _, b in group]
    starting_ref = ref.state(left)
    starting_target = target.state(right)
    for mode in ('pointer', 'Enter', 'Space'):
        moved = set()
        # The initially selected member of an exclusive group needs a peer selected
        # before it can yield an observable change. Repeat its first activation last.
        for pos in [*range(len(group)), 0]:
            if time.monotonic() > deadline:
                raise _NotProved('probe_budget')
            before, prior = ref.state(left), target.state(right)
            ref.activate(left[pos], 'pointer')
            target.activate(right[pos], mode)
            after, actual = ref.state(left), target.state(right)
            if not clean():
                raise _NotProved('probe_side_effect')
            if _observed_transition(before, after, prior, actual, pos):
                moved.add(pos)
            ref_count, actual_count = ref.count(left[pos]), target.count(right[pos])
            if ref_count is not None or actual_count is not None:
                if not (ref_count and actual_count and ref_count['valid'] and actual_count['valid']
                        and ref_count['keys'] == actual_count['keys']):
                    raise _NotProved('collection_count')
        if len(moved) != len(group):
            raise _NotProved('reference_no_transition' if mode == 'pointer' else 'keyboard_effect')
    # Restore the observed initial selection through real inputs, so later peers and
    # bound counts are measured under the same filters as the captured scene.
    for initially_pressed in ('true', 'false'):
        for pos, wanted in enumerate(starting_target['pressed']):
            if wanted != initially_pressed or target.state(right)['pressed'][pos] == wanted:
                continue
            before, prior = ref.state(left), target.state(right)
            ref.activate(left[pos], 'pointer')
            target.activate(right[pos], 'pointer')
            _observed_transition(before, ref.state(left), prior, target.state(right), pos)
    end_ref, end_target = ref.state(left), target.state(right)
    if (not clean() or end_ref['styles'] != end_target['styles'] or
            end_target['pressed'] != starting_target['pressed'] or
            end_ref['rows'] != starting_ref['rows'] or end_target['rows'] != starting_target['rows']):
        raise _NotProved('scene_not_restored')


def _pair(ref, target, controls):
    by_parent = defaultdict(list)
    for t in target.data:
        row = controls[t['slot']]
        if row['role'] not in ('button','toggleButton') or not row['states'].get('exposed'):
            continue
        options = [r for r in ref.data if all(abs(x-y)<=1 for x,y in zip(r['box'], t['box'], strict=True))]
        if len(options) != 1:
            by_parent[t['parent']].append((None,t,'ambiguous_match'))
            continue
        r = options[0]
        private_label = ' '.join(row['name'].split())
        same_text = (r['bound'] == t['bound'] and (t['bound'] is not None or r['text'] == t['text']))
        if not same_text or private_label not in (t['text'],t['full']):
            by_parent[t['parent']].append((None,t,'label_difference'))
        else:
            by_parent[t['parent']].append((r,t,None))
    return by_parent


def prove(reference, product, target_controls, binding=None):
    """Return ordered (reference insertion slot, product ordinal) plus text-free failures."""
    from playwright.sync_api import Error
    verified, issues = [], []
    missing_count = [{'reason':'collection_not_proved'}] if binding else []
    if reference is None or product is None:
        return verified, missing_count
    ref_region, ref_selector, ref_clean = reference
    target_region, target_selector, target_clean = product
    deadline = time.monotonic() + 10
    try:
        target = _Scene(target_region, target_selector, 'target', None, binding)
        if not target.data:
            return [], missing_count
        ref = _Scene(ref_region, ref_selector, 'reference', [x['box'] for x in target.data], binding)
        groups = _pair(ref, target, target_controls)
        ordered = [(r['index'],t['index']) for group in groups.values() for r,t,err in group if r is not None]
        if [r for r,t in sorted(ordered,key=lambda pair:pair[1])] != sorted({r for r,t in ordered}):
            return [], [{'reason':'ambiguous_order'}, *missing_count]
        for group in groups.values():
            first = group[0][1]['slot'] + 1
            try:
                bad = next((err for _,_,err in group if err),None)
                if bad:
                    raise _NotProved(bad)
                if len({r['parent'] for r,_,_ in group}) != 1:
                    raise _NotProved('ambiguous_group')
                pairs = [(r,t) for r,t,_ in group]
                _exercise(pairs, ref, target, deadline, lambda: ref_clean() and target_clean())
                verified.extend((r['slot'],t['slot']) for r,t in pairs)
            except _NotProved as exc:
                issues.append({'position':first,'count':len(group),'reason':str(exc)})
        if binding:
            counted = {r['slot'] for r in target.data if r['bound'] is not None}
            certified = {slot for _, slot in verified}
            if not counted or len(counted) != ref.bound_count or len(counted) != target.bound_count or not counted <= certified:
                issues.extend(missing_count)
        return sorted(verified,key=lambda pair:pair[1]), issues
    except (Error, ValueError, IndexError, KeyError, TypeError):
        return [], [{'reason':'probe_unavailable'}, *missing_count]
