"""Operator-owned state evidence reaches the same MCP registration, submission and history."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import gargli
from gargli.mcp_tools import ToolSession


ROOT = Path(__file__).resolve().parents[1]
HTML = """<!doctype html><meta charset="utf-8">
<style>body{margin:0}main{width:240px;height:160px;background:white}
#marker{width:18px;height:12px;background:#3159ca;margin-left:3px}
#report{display:none}
@media print {
  #switch{display:none}
  #report{display:block;border-top:3px solid black}
}</style>
<main><button id="switch" onclick="document.getElementById('details').hidden=false">Details</button>
<p id="report">Review summary</p>
<section id="details" hidden><h1>Details</h1><div id="marker"></div></section></main>"""

FUNCTIONAL_CHECK = """import json
from pathlib import Path
from playwright.sync_api import sync_playwright

with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page()
    page.goto(Path('product/screen.html').resolve().as_uri())
    closed = page.locator('#details').is_hidden()
    page.get_by_role('button', name='Details').click()
    opened = page.get_by_role('heading', name='Details').is_visible()
    browser.close()
print(json.dumps({'cases':[{'id':'action', 'status':'PASS' if closed and opened else 'FAIL',
                            'observed':'Checked visibility before and after an actual button click.'}]}))
"""

# The installed checker uses its pinned package. This test's child selects the
# same source under test as ToolSession while retaining isolated Python imports.
DRIVER = """import json, os, runpy, sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
request = json.loads(Path(os.environ['GARGLI_DESIGN_STATE_REQUEST']).read_bytes())
mode = sys.argv[2]
if mode == 'wrong-snapshot':
    request['snapshot'] = '0' * 64
from gargli.design_states import capture_keyboard, capture_screen, pdf_observation

def keyboard(request, parent, case, side, page, *, input_sha256):
    return capture_keyboard(request, parent, case, side, page, input_sha256=input_sha256,
                            observe=lambda p: {'open':p.locator('#details').is_visible()})

def print_view(request, parent, case, side, page, *, input_sha256):
    # The same paper report must render identically with the pointer on or off the screen button.
    if side == 'reference':
        page.locator('#switch').hover()
    else:
        page.mouse.move(500, 400)
    data = page.pdf(format='A4', print_background=True)
    return pdf_observation(request, parent, case, side, data, input_sha256=input_sha256)

report = runpy.run_path('checks/collect_screens.py')['collect'](
    request, capturers={'screen': capture_screen, 'keyboard': keyboard, 'a4': print_view})
row, = report['cases']
if mode == 'missing':
    row['states'].pop()
if mode == 'missing-with-difference':
    row['states'].pop(0)
if mode == 'duplicate':
    row['states'][1] = row['states'][0]
print(json.dumps(report))
"""


class RequiredStateService(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for folder in ('reference', 'product', 'checks'):
            (self.root / folder).mkdir()
        (self.root / 'reference/screen.html').write_text(HTML)
        (self.root / 'product/screen.html').write_text(HTML)
        (self.root / 'reference/brief.txt').write_text('Implement the business screen as designed.')
        shutil.copyfile(ROOT / 'examples/design-states/collect_screens.py',
                        self.root / 'checks/collect_screens.py')
        (self.root / 'checks/driver.py').write_text(DRIVER)
        (self.root / 'checks/feature.py').write_text(FUNCTIONAL_CHECK)
        base = {'region': 'body', 'reference': 'reference/screen.html', 'target': 'product/screen.html',
                'reference_selector': 'body', 'target_selector': 'body', 'viewport': {'width': 1280, 'height': 800},
                'max_changed_fraction': 0, 'geometry_tolerance_px': 0}
        self.manifest = {'regions': [{'id':'body', 'label':'Business screen', 'aliases':[]}],
                         'cases': [dict(base, id='initial', state='closed'),
                                   dict(base, id='details', state='open',
                                        actions=[{'kind':'click', 'reference_selector':'#switch',
                                                  'target_selector':'#switch'}])],
                         'requirements': [{'id':'screen', 'states':[{'case':'initial', 'kind':'screen'},
                                                                    {'case':'details', 'kind':'screen'}]}]}
        (self.root / 'reference/manifest.json').write_text(json.dumps(self.manifest))
        common = {'version':'1', 'format':'cases-json', 'target_mode':'local-process',
                  'timeout_seconds':120}
        self.config = {'root':'.', 'task':'state-gate', 'environment':'local', 'project_scope':'ui',
                       'baseline':['reference','checks'], 'target':['product'],
                       'design':{'request':'reference/brief.txt','manifest':'reference/manifest.json',
                                 'state_checker':'reviewed'},
                       'checkers':{'reviewed':dict(common, argv=[sys.executable, '-I','-B','checks/driver.py',
                                                                 str(Path(gargli.__file__).resolve().parent.parent),
                                                                 'complete']),
                                   'feature':dict(common, argv=[sys.executable,'-I','-B','checks/feature.py'])}}
        self.path = self.root / 'gargli.json'
        self.checklist = {'request':'Implement the business screen', 'include':['Business screen'],
                          'exclude':[], 'items':[{'id':'feature','checker':'feature','case':'action',
                                                  'expectation':'Open action available', 'basis':'Business brief',
                                                  'evidence_requirements':['case_result']}]}

    def register(self, mode):
        self.config['checkers']['reviewed']['argv'][-1] = mode
        self.path.write_text(json.dumps(self.config))
        self.session = ToolSession(self.path)
        result = self.session.call('gargli_register', {'checklist':self.checklist})
        self.assertEqual(result['items'], 2)
        self.assertEqual(result['design_scope']['required_items'], ['screen'])
        return result

    def submit(self, registered, request):
        args = {'contract':registered['contract'], 'snapshot':self.session.call('gargli_status', {})['snapshot'],
                'request_id':request}
        with patch('gargli.design_runner.run', side_effect=AssertionError('unexpected native design dispatch')):
            run = self.session.call('gargli_submit', args)
        reread = self.session.call('gargli_status', {'run_id':run['run_id']})
        self.assertEqual(reread['result'], run['result'])
        self.assertEqual(set(run['result']['receipts']), {'feature', 'reviewed'})
        rows = {row['id']:row for row in run['result']['items']}
        self.assertEqual((len(run['result']['items']), set(rows)), (2, {'screen', 'feature'}))
        self.assertEqual(rows['feature']['status'], 'PASS')
        return run, rows['screen']

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "install Gargli's design extra")
    def test_css_defect_only_in_open_state_blocks_pass_until_fixed(self):
        target = self.root / 'product/screen.html'
        target.write_text(HTML.replace('margin-left:3px', 'margin-left:7px'))
        registered = self.register('complete')
        wrong, row = self.submit(registered, 'shifted')
        self.assertEqual((wrong['current_verdict'], row['status']), ('CHANGES_REQUIRED', 'FAIL'), row)
        self.assertEqual([(s['case'], s['status']) for s in row['state_results']],
                         [('initial', 'PASS'), ('details', 'FAIL')])
        self.assertGreater(row['state_results'][1]['changed_pixels'], 0)
        self.assertEqual([s['case'] for s in wrong['result']['feedback'][0]['states_to_review']], ['details'])
        target.write_text(HTML)
        repaired, row = self.submit(registered, 'fixed')
        self.assertEqual((repaired['current_verdict'], row['status']), ('PASSED', 'PASS'), row)
        self.assertEqual([s['status'] for s in row['state_results']], ['PASS', 'PASS'])
        self.assertNotEqual(repaired['run_id'], wrong['run_id'])
        self.assertEqual(self.session.call('gargli_status', {'run_id':wrong['run_id']})['result'], wrong['result'])

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "install Gargli's design extra")
    def test_missing_duplicate_and_other_snapshot_never_pass_the_parent(self):
        for mode in ('missing', 'duplicate', 'wrong-snapshot'):
            with self.subTest(mode=mode):
                self.config['task'] = 'state-' + mode
                run, row = self.submit(self.register(mode), mode)
                self.assertEqual((run['current_verdict'], row['status']), ('UNVERIFIED', 'UNVERIFIED'), row)
                expected = ['PASS', 'UNVERIFIED'] if mode == 'missing' else ['UNVERIFIED', 'UNVERIFIED']
                self.assertEqual([s['status'] for s in row['state_results']], expected)
                needs = [s['case'] for s in row['state_results'] if s['status'] != 'PASS']
                self.assertEqual([s['case'] for s in run['result']['feedback'][0]['states_to_review']], needs)

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "install Gargli's design extra")
    def test_missing_child_preserves_an_observed_defect_in_parent_feedback(self):
        (self.root / 'product/screen.html').write_text(HTML.replace('margin-left:3px', 'margin-left:7px'))
        result, row = self.submit(self.register('missing-with-difference'), 'one-defect-one-missing')
        self.assertEqual((result['current_verdict'], row['status']), ('UNVERIFIED', 'UNVERIFIED'), row)
        reviewed, = result['result']['feedback']
        self.assertEqual([(s['case'], s['status']) for s in reviewed['states_to_review']],
                         [('initial','UNVERIFIED'), ('details','FAIL')])
        self.assertGreater(row['state_results'][1]['changed_pixels'], 0)

    def select_print_and_keyboard(self):
        # Both observations use the original screen, with distinct operator-owned states.
        first, second = self.manifest['cases']
        first.update(id='keyboard', state='open with keyboard')
        second.update(id='printout', state='A4 sheet')
        second.pop('actions')
        self.manifest['requirements'][0]['states'] = [
            {'case':'keyboard', 'kind':'keyboard', 'keys':['Tab','Enter']}, {'case':'printout', 'kind':'a4'}]
        (self.root / 'reference/manifest.json').write_text(json.dumps(self.manifest))

    @unittest.skipUnless(importlib.util.find_spec("playwright") and shutil.which("pdfinfo") and shutil.which("pdftoppm"),
                         "requires Chromium and Poppler")
    def test_keyboard_action_and_actual_a4_page_both_required_under_one_id(self):
        self.select_print_and_keyboard()
        target = self.root / 'product/screen.html'
        no_enter = "<script>onkeydown=e=>{if(e.key==='Enter')e.preventDefault()}</script>"
        broken = HTML.replace('<main>', no_enter+'<main>').replace('3px solid black', '9px solid black')
        target.write_text(broken)
        registered = self.register('complete')
        wrong, row = self.submit(registered, 'wrong-key-and-print')
        self.assertEqual(wrong['current_verdict'], 'CHANGES_REQUIRED', row)
        keyboard, paper = row['state_results']
        self.assertEqual((keyboard['status'], keyboard['different_key_steps']), ('FAIL', [2]), keyboard)
        self.assertEqual(paper['status'], 'FAIL', paper)
        self.assertEqual(len(paper['pages']), 1)
        self.assertTrue(paper['pages'][0]['size_match'])
        self.assertGreater(paper['pages'][0]['changed_fraction'], 0)
        self.assertEqual([s['case'] for s in wrong['result']['feedback'][0]['states_to_review']], ['keyboard','printout'])
        target.write_text(HTML)
        correct, row = self.submit(registered, 'restored-key-and-print')
        self.assertEqual(correct['current_verdict'], 'PASSED', row)
        keyboard, paper = row['state_results']
        self.assertEqual(keyboard['different_key_steps'], [])
        self.assertEqual(paper['pages'][0]['changed_fraction'], 0)
        self.assertEqual(paper['pages'][0]['reference_sha256'], paper['pages'][0]['current_sha256'])

    def test_absent_pdf_renderer_marks_only_print_parent_in_readonly_preflight(self):
        self.select_print_and_keyboard()
        with patch('gargli.design_states.pdf_tools_identity', return_value={'pdfinfo':None, 'pdftoppm':None}):
            self.register('complete')
            preflight = self.session.call('gargli_status', {'preflight':True})
            self.assertFalse(preflight['ready'])
            affected = {item['id'] for item in preflight['items'] if 'PRINT_RENDERER_UNAVAILABLE' in item['issues']}
            self.assertEqual(affected, {'screen'})
            self.assertTrue(next(item['ready'] for item in preflight['items'] if item['id'] == 'feature'))

    def test_stdio_advertises_same_three_tools_without_opening_qa_history(self):
        self.path.write_text(json.dumps(self.config))
        packets = [
            {'jsonrpc':'2.0', 'id':1, 'method':'initialize',
             'params':{'protocolVersion':'2025-11-25','capabilities':{},'clientInfo':{'name':'suite','version':'1'}}},
            {'jsonrpc':'2.0', 'method':'notifications/initialized'},
            {'jsonrpc':'2.0', 'id':2, 'method':'tools/list','params':{}},
        ]
        result = subprocess.run([sys.executable, '-B', '-m', 'gargli.mcp', '--config', str(self.path)],
                                cwd=ROOT, input=''.join(json.dumps(p)+'\n' for p in packets), text=True,
                                capture_output=True, timeout=15, check=True)
        init, listing = [json.loads(line)['result'] for line in result.stdout.splitlines()]
        self.assertEqual(init['serverInfo']['version'], gargli.__version__)
        self.assertEqual({t['name'] for t in listing['tools']}, {'gargli_register','gargli_submit','gargli_status'})
        self.assertFalse((self.root / '.gargli/history.db').exists())
