"""Exercise the public design comparison with local, independently mutable UI pairs."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

from gargli.design_browser import browser_session, compare


STYLE = """
  body { margin: 0; font: 14px sans-serif; }
  main { padding: 12px; }
  .filters { position: relative; display: flex; width: 230px; }
  .choice { display: inline-block; box-sizing: border-box; padding: 6px 12px;
            background: #eee; color: #111; cursor: pointer; }
  .chosen { background: #224578; color: white; }
  .overlap { position: absolute; left: 0; top: 0; }
"""

CLICK = """
  const group = document.querySelector('.filters');
  group.addEventListener('click', event => {
    const selected = event.target.closest('.choice');
    if (!selected || !group.contains(selected)) return;
    for (const choice of group.querySelectorAll('.choice')) {
      const active = choice === selected;
      choice.classList.toggle('chosen', active);
      if (choice.hasAttribute('aria-pressed')) choice.setAttribute('aria-pressed', String(active));
    }
  });
"""

KEYS = """
  group.addEventListener('keydown', event => {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    event.preventDefault();
    event.target.click();
  });
"""


def choices(enhanced=False, counts=None):
    result = []
    for index, label in enumerate(('Open', 'Closed')):
        state = index == 0
        style = 'choice chosen' if state else 'choice'
        attributes = f'class="{style}" data-phase="{label}"'
        if enhanced:
            attributes += f' role="button" tabindex="0" aria-pressed="{str(state).lower()}"'
        text = label
        if counts is not None:
            period = ' 30 days' if state else ''
            text = f'{label}{period} <b class="badge">{counts[index]}</b>'
        result.append(f'<span {attributes}>{text}</span>')
    return ''.join(result)


def page(markup, script, *, tail='<button>Export</button>', css=STYLE):
    return (f'<!doctype html><meta charset="utf-8"><style>{css}</style>'
            f'<main><div class="filters">{markup}</div>{tail}</main><script>{script}</script>')


COUNT_BINDING = {'buttons': '.filters .choice', 'value': '.badge', 'rows': 'tbody tr',
                 'key': '.ticket', 'basis': 'Mock data spec, §2. Counts illustrate larger queues.'}


def collection(enhanced, counts):
    rows = ('<table><tbody><tr data-phase="Open"><td class="ticket">A1</td></tr>'
            '<tr data-phase="Closed" hidden><td class="ticket">B1</td></tr>'
            '<tr data-phase="Closed" hidden><td class="ticket">C1</td></tr></tbody></table>')
    filtering = """
      group.addEventListener('click', event => {
        const phase = event.target.closest('.choice').dataset.phase;
        for (const row of document.querySelectorAll('tr')) row.hidden = row.dataset.phase !== phase;
      });
    """
    return page(choices(enhanced, counts), CLICK + filtering + (KEYS if enhanced else ''), tail=rows,
                css=STYLE + '.badge { display: inline-block; width: 2ch; }')


@unittest.skipUnless(importlib.util.find_spec('playwright'), 'requires the design extra')
class ToggleEquivalenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        session = browser_session()
        cls.browser = session.__enter__()
        cls.addClassCleanup(session.__exit__, None, None, None)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for side in ('reference', 'product'):
            (self.root / side).mkdir()

    def observe(self, reference, product, **options):
        for directory, contents in (('reference', reference), ('product', product)):
            (self.root / directory / 'index.html').write_text(contents, encoding='utf-8')
        case = dict(reference='reference/index.html', target='product/index.html', region='body',
                    reference_selector='main', target_selector='main', viewport={'width': 480, 'height': 360})
        case.update(options)
        return compare(self.root, case, baseline=['reference'], target_roots=['product'], browser=self.browser)

    def test_pointer_choice_can_gain_programmatic_state_and_keyboard_operation(self):
        result = self.observe(page(choices(), CLICK), page(choices(True), CLICK + KEYS))
        self.assertEqual(result['status'], 'PASS', result['observed'])
        self.assertEqual(result['visual_evidence']['changed_pixels'], 0)
        self.assertTrue(result['visual_evidence']['controls_match'])
        proof = result['visual_evidence']['control_comparison']['verified_toggle_buttons']
        self.assertEqual(proof['count'], 2)
        self.assertEqual(proof['evidence'], 'reference_pointer_and_product_pointer_enter_space')

    def test_keyboard_state_and_focus_mutations_with_identical_initial_pixels(self):
        reference = page(choices(), CLICK)
        enhanced = choices(True)
        variants = {
            'no keyboard operation': page(enhanced, CLICK),
            'Space only': page(enhanced, CLICK + KEYS.replace("event.key !== 'Enter' && ", "")),
            'Enter only': page(enhanced, CLICK + KEYS.replace(" && event.key !== ' '", "")),
            'keyboard selects the wrong peer': page(enhanced, CLICK + KEYS.replace(
                'event.target.click()', "group.querySelector('.choice').click()")),
            'pressed state remains at startup value': page(enhanced, CLICK.replace(
                "choice.setAttribute('aria-pressed', String(active))", "void active") + KEYS),
            'inverted initially pressed state': page(enhanced.replace('aria-pressed="false"', 'aria-pressed="true"'), CLICK + KEYS),
            'removed from tab order': page(enhanced.replace('tabindex="0"', 'tabindex="-1"'), CLICK + KEYS),
            'unavailable to assistive technology': page(enhanced.replace('tabindex', 'aria-hidden="true" tabindex'), CLICK + KEYS),
            'disabled': page(enhanced.replace('tabindex', 'aria-disabled="true" tabindex'), CLICK + KEYS),
            'accessible label disagrees': page(enhanced.replace('tabindex', 'aria-label="Different task" tabindex'), CLICK + KEYS),
            'different role': page(enhanced.replace('role="button"', 'role="link"'), CLICK + KEYS),
        }
        for fault, product in variants.items():
            with self.subTest(fault=fault):
                result = self.observe(reference, product)
                self.assertNotEqual(result['status'], 'PASS', result['observed'])

    def test_reference_needs_unique_observable_pointer_behavior(self):
        for fault, reference in {
            'decorative imitation': page(choices(), ''),
            'identical overlapping choices': page(choices() + '<span class="choice chosen overlap">Open</span>', CLICK),
        }.items():
            with self.subTest(fault=fault):
                result = self.observe(reference, page(choices(True), CLICK + KEYS))
                self.assertNotEqual(result['status'], 'PASS', result['observed'])

    def test_css_display_order_cannot_hide_a_reversed_keyboard_order(self):
        reference = page(choices(), CLICK)
        first, second = choices(True).split('</span>', 1)
        reversed_dom = second + first + '</span>'
        original_visual_order = STYLE + '.choice:last-child { order: -1; }'
        result = self.observe(reference, page(reversed_dom, CLICK + KEYS, css=original_visual_order))
        self.assertEqual(result['visual_evidence']['changed_pixels'], 0)
        self.assertNotEqual(result['status'], 'PASS', result['observed'])

    def test_private_labels_and_observed_values_stay_out_of_public_diagnostics(self):
        label = 'private-filter-fixture-text'
        value = 'private-rendered-row-fixture'
        result = self.observe(page(choices().replace('Closed', label), CLICK, tail=f'<p>{value}</p>'),
                              page(choices(True).replace('Closed', label), CLICK, tail=f'<p>{value}</p>'))
        self.assertNotEqual(result['status'], 'PASS', result['observed'])
        self.assertNotIn(label, str(result))
        self.assertNotIn(value, str(result))

    def test_selected_decoration_cannot_substitute_for_the_observed_filter_result(self):
        rows = ('<table><tbody><tr data-state="Open"><td>Parcel A</td></tr>'
                '<tr data-state="Closed" hidden><td>Parcel B</td></tr></tbody></table>')
        filter_script = """
          group.addEventListener('click', event => {
            for (const row of document.querySelectorAll('tr'))
              row.hidden = row.dataset.state !== event.target.textContent;
          });
        """
        reference = page(choices(), CLICK + filter_script, tail=rows)
        good = self.observe(reference, page(choices(True), CLICK + KEYS + filter_script, tail=rows))
        self.assertEqual(good['status'], 'PASS', good['observed'])
        wrong = self.observe(reference, page(choices(True), CLICK + KEYS, tail=rows))
        self.assertNotEqual(wrong['status'], 'PASS', wrong['observed'])

    def test_filter_returning_the_right_members_in_the_wrong_order_still_differs(self):
        rows = ('<ol><li>Parcel A</li><li hidden>Parcel B</li><li hidden>Parcel C</li></ol>')
        filtering = """
          group.addEventListener('click', event => {
            const open = event.target.closest('.choice').dataset.phase === 'Open';
            for (const item of document.querySelectorAll('li')) item.hidden = (item.textContent === 'Parcel A') !== open;
          });
        """
        reorder = """
          group.addEventListener('click', event => {
            if (event.target.closest('.choice').dataset.phase !== 'Closed') return;
            const list = document.querySelector('ol');
            list.insertBefore(list.lastElementChild, list.children[1]);
          });
        """
        result = self.observe(page(choices(), CLICK + filtering, tail=rows),
                              page(choices(True), CLICK + filtering + reorder + KEYS, tail=rows))
        self.assertNotEqual(result['status'], 'PASS', result['observed'])

    def test_ordinary_paragraph_filter_result_is_observable(self):
        tail = '<p>Showing open tickets</p>'
        message = """
          group.addEventListener('click', event => {
            const phase = event.target.closest('.choice').dataset.phase;
            document.querySelector('p').textContent = 'Showing ' + phase.toLowerCase() + ' tickets';
          });
        """
        result = self.observe(page(choices(), CLICK + message, tail=tail),
                              page(choices(True), CLICK + KEYS, tail=tail))
        self.assertNotEqual(result['status'], 'PASS', result['observed'])

    def test_enhancement_never_erases_unrelated_control_errors_or_css_changes(self):
        tail = '<a href="summary.html">Summary</a><button>Export</button>'
        reordered = '<button>Export</button><a href="summary.html">Summary</a>'
        reference = page(choices(), CLICK, tail=tail)
        enhanced = choices(True)
        for fault, product in {
            'unrelated control removed': page(enhanced, CLICK + KEYS, tail='<button>Export</button>'),
            'wrong destination': page(enhanced, CLICK + KEYS, tail=tail.replace('summary.html', 'other.html')),
            'unrelated controls reordered': page(enhanced, CLICK + KEYS, tail=reordered),
            'unrelated extra control': page(enhanced, CLICK + KEYS, tail=tail + '<button>More</button>'),
            'colors differ': page(enhanced, CLICK + KEYS, tail=tail, css=STYLE + 'main { background: #000; }'),
        }.items():
            with self.subTest(fault=fault):
                result = self.observe(reference, product)
                self.assertEqual(result['status'], 'FAIL', result['observed'])

    def test_reviewed_numeric_badges_match_only_when_filtered_keys_and_actual_counts_agree(self):
        reference = collection(False, (5, 8))
        product = collection(True, (1, 2))
        options = {'toggle_count': COUNT_BINDING, 'max_changed_fraction': 0.01}
        ok = self.observe(reference, product, **options)
        self.assertEqual(ok['status'], 'PASS', ok['observed'])
        self.assertGreater(ok['visual_evidence']['changed_pixels'], 0)
        self.assertLessEqual(ok['progress_metrics']['changed_fraction']['value'], options['max_changed_fraction'])
        # Removing the optional binding leaves different numeric labels subject to strict comparison.
        unbound = self.observe(reference, product, max_changed_fraction=0.01)
        self.assertEqual(unbound['status'], 'FAIL', unbound['observed'])
        # A key may be an ordinary hidden data row before activation; validate its identity after selection.
        for fault, source, target in (
            ('count differs from visible rows', reference, collection(True, (1, 3))),
            ('sample exceeds illustrated total', collection(False, (5, 1)), product),
            ('literal label number changed', reference, product.replace('30 days', '60 days')),
            ('nonnumeric badge', reference, product.replace('>2</b>', '>?</b>')),
            ('missing key', reference, product.replace('class="ticket">B1', '>B1')),
            ('duplicate keys', reference, product.replace('>C1<', '>B1<')),
            ('wrong key with the correct count', reference, product.replace('>B1<', '>R1<')),
            ('key repeated as another column', reference, product.replace('>B1</td>', '>B1</td><td class="ticket">X</td>')),
            ('role loss despite valid count', reference, product.replace('role="button"', 'role="link"')),
        ):
            with self.subTest(fault=fault):
                result = self.observe(source, target, **options)
                self.assertNotEqual(result['status'], 'PASS', result['observed'])

    def test_literal_period_and_unselected_label_leaf_stay_strict(self):
        reference = collection(False, (1, 2))
        changed = collection(True, (1, 2)).replace('30 days', '60 days')
        limited = dict(COUNT_BINDING, buttons='.choice[data-phase="Closed"]')
        for options in ({}, {'toggle_count': limited}):
            with self.subTest(registered=bool(options)):
                result = self.observe(reference, changed, max_changed_fraction=0.01, **options)
                self.assertEqual(result['status'], 'FAIL', result['observed'])

    def test_declared_collection_with_no_eligible_choices_cannot_receive_unobserved_credit(self):
        reference = collection(False, (5, 8))
        bad_binding = dict(COUNT_BINDING, buttons='#unrelated .choice')
        for fault, product, binding in (
            ('no corresponding group', collection(True, (5, 8)), bad_binding),
            ('all product button roles removed', collection(False, (5, 8)), COUNT_BINDING),
        ):
            with self.subTest(fault=fault):
                result = self.observe(reference, product, toggle_count=binding, max_changed_fraction=0.01)
                self.assertNotEqual(result['status'], 'PASS', result['observed'])


if __name__ == '__main__':
    unittest.main()
