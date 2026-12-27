"""Grade individual Chromium, keyboard and PDF states across three independent HTTP origins."""
import copy
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlsplit
import unittest

from gargli import inputs
from gargli.design_states import pdf_tools_identity
from gargli.mcp_tools import ToolSession


def digest(value):
    return hashlib.sha256(value).hexdigest()


CSS = ("body{margin:0;font:16px sans-serif;background:white}"
       "button{width:100px}#badge{width:80px;height:30px;background:#1474b2}")
BODY = ('<main><h1>Application</h1><button onclick="document.querySelector(\'#detail\').hidden=false">'
        'Review</button><section id="detail" hidden>Approved</section><div id="badge"></div></main>')
REFERENCE = ('<!doctype html><meta charset="utf-8"><style>'+CSS+'</style>'+BODY)
# Verification keys are fixed and public *only* in this isolated synthetic fixture.
KEYS = {service: digest(('synthetic-key-for-'+service).encode()) for service in ('cms','static','sis')}

# This interpreter's source root is injected solely to exercise the checkout.
COLLECTOR = '''import hashlib,hmac,json,os,sys
from pathlib import Path
from urllib.request import urlopen
sys.path.insert(0,sys.argv[1])
cfg=json.loads(Path('checks/endpoints.json').read_bytes())
origins,keys=cfg['origins'],cfg['test_keys']
mode=sys.argv[2]
digest=lambda b:hashlib.sha256(b).hexdigest()
if os.environ["GARGLI_SERVICE_PHASE"] == "identity":
    members={}
    for k,origin in origins.items():
        with urlopen(origin+'/identity',timeout=2) as r:
            members[k]=json.load(r)
    print(json.dumps({'component_identities':members}))
    sys.exit(0)

from gargli.design_state_service import capture_target
from gargli.design_states import capture_screen, capture_keyboard, pdf_observation, record_state
from playwright.sync_api import sync_playwright

req=json.loads(Path(os.environ['GARGLI_DESIGN_STATE_REQUEST']).read_bytes())
cases={c['id']:c for c in req['cases']}

def verify_response(response):
    member,= [k for k,origin in origins.items() if response.url.startswith(origin+'/')]
    payload=response.headers.get('x-fixture-receipt')
    if not payload: raise ValueError('Missing measured response receipt')
    sig=response.headers.get('x-fixture-signature','')
    if not hmac.compare_digest(hmac.new(keys[member].encode(),payload.encode(),'sha256').hexdigest(),sig):
        raise ValueError('Invalid fixture signature')
    fields=json.loads(payload)
    if fields['url']!=response.url or fields['status']!=response.status or fields['body_sha256']!=digest(response.body()):
        raise ValueError('Mismatch between the signed response and browser bytes')
    return {'service_identity':fields['identity'],'body_sha256':fields['body_sha256'],
            'receipt_sha256':digest(payload.encode())}

def open_state(page,case):
    cid=case['id']
    if mode=='earlier-state' and cid=='key-state':
        cid='initial'
    if mode=='local-target' and cid=='key-state':
        page.goto((Path(req['source_root'])/case['reference']).as_uri())
        return None
    if ((cid=='print-state' and mode in ('popup','wrong-popup')) or
            (cid=='initial' and mode in ('reviewed-button-popup','wrong-button-popup','swapped-button-popup'))):
        page.goto(origins['cms']+'/preview')
        with page.expect_popup() as opened:
            page.get_by_role('button',name='Print').click()
        popup=opened.value
        popup.wait_for_function("() => document.body.dataset.ready === 'yes'")
        if popup.locator('body').get_attribute('data-state')!=cid: raise ValueError('Wrong print target')
        return popup
    url=origins['cms']+'/screen/'+cid
    if cid=='key-state' and mode in ('reviewed-notice','wrong-notice'):
        url+='?notice='+('correct' if mode=='reviewed-notice' else 'different')
    doc=page.goto(url)
    page.wait_for_function("() => document.body.dataset.ready === 'yes'")
    # The checker knows the reviewed synthetic state; it must observe the live value.
    # Deliberately don't reject the 'earlier-state' control here: core must require
    # this child’s document and API routes even though the two pages look alike.
    observed=page.locator('body').get_attribute('data-state')
    if observed!=cid: raise ValueError('Did not enter the requested fixture state')
    return doc

def outcome(page):
    return {'detail_visible':page.locator('#detail').is_visible()}

def single(browser,parent,state,case):
    con=browser.new_context(viewport=case['viewport'],device_scale_factor=1,reduced_motion='reduce',
                            color_scheme='light',timezone_id='UTC',service_workers='block')
    try:
        ref=con.new_page()
        path=Path(req['source_root'])/case['reference']
        ref.goto(path.as_uri())
        sha=digest(path.read_bytes())
        args=(req,parent,case['id'],'reference')
        if state['kind']=='screen':
            a=capture_screen(*args,ref,input_sha256=sha)
        elif state['kind']=='keyboard':
            a=capture_keyboard(*args,ref,input_sha256=sha,observe=outcome)
        else:
            pdf=ref.pdf(format='A4',print_background=True,prefer_css_page_size=True)
            a=pdf_observation(*args,pdf,input_sha256=sha)
    finally: con.close()
    con=browser.new_context(viewport=case['viewport'],device_scale_factor=1,reduced_motion='reduce',
                            color_scheme='light',timezone_id='UTC',service_workers='block')
    try:
        b=capture_target(req,parent,case['id'],con.new_page(),open_state=open_state,
                         verify_response=verify_response,observe=outcome if state['kind']=='keyboard' else None)
    finally: con.close()
    return record_state(req,parent,case['id'],reference=a,current=b)

rows=[]
with sync_playwright() as pw:
    browser=pw.chromium.launch()
    for group in req['requirements']:
        parent=group['id']
        proofs=[]
        for state in group['states']:
            cid=state['case']
            if mode=='omit' and cid=='key-state': continue
            try:
                proof=single(browser,parent,state,cases[cid])
            except ValueError as error:
                # Avoid emitting any service URL, cookies, response body or credentials.
                continue
            proofs.append(proof)
        if mode=='reuse' and parent=='APPLICATION':
            proofs[1]={**proofs[0],'case':'key-state'}
        rows.append({'id':parent,'status':'OBSERVED','states':proofs})
    browser.close()
print(json.dumps({'cases':rows}))
'''


class FixtureHTTP(BaseHTTPRequestHandler):
    def log_message(self,*_):
        pass

    def do_GET(self):
        site=self.server
        path=urlsplit(self.path).path
        site.hits.append(path)
        if path=='/identity':
            identity=site.member.copy()
            if site.mode in ('rolled','wrong-before') and site.member['service']=='sis' and site.hits.count(path)==(2 if site.mode=='rolled' else 1):
                identity['instance']='0'*64
            self.reply(json.dumps(identity).encode(),'application/json')
            return
        service=site.member['service']
        if service=='cms' and path=='/preview':
            owner='static' if site.mode in ('wrong-popup','wrong-button-popup') else 'cms'
            state='initial' if site.mode in ('reviewed-button-popup','wrong-button-popup','swapped-button-popup') else 'print-state'
            target=json.dumps(site.origins[owner]+'/screen/'+state)
            self.reply(("<!doctype html><button onclick='window.open("+target+")'>Print</button>").encode(),
                       'text/html',observe=True)
        elif (service=='cms' or (service=='static' and path in ('/screen/print-state','/screen/initial'))) and path.startswith('/screen/'):
            state=path.rsplit('/',1)[-1]
            link=f'<link rel="stylesheet" href="{site.origins["static"]}/assets/style.css?state={state}">'
            script=f"""<script>fetch({json.dumps(site.origins['sis']+'/state/'+state)})
                      .then(r=>r.json()).then(s=>{{document.body.dataset.state=s.id;document.body.dataset.ready='yes'}})
                      </script>"""
            if state=='independent':
                script="<script>document.body.dataset.state='independent';document.body.dataset.ready='yes'</script>"
            if state=='initial' and site.mode in ('reviewed-button','wrong-button-instance',
                                                  'reviewed-button-popup','wrong-button-popup','swapped-button-popup'):
                endpoint=json.dumps(site.origins['sis']+'/state/after-review')
                script += f"""<script>
                    const button=document.querySelector('button');
                    button.setAttribute('aria-label','Open review');
                    button.onclick=async () => {{
                        const response=await fetch({endpoint});
                        const data=await response.json();
                        if (data.id==='after-review') document.querySelector('#detail').hidden=false;
                    }};
                </script>"""
            body=('<!doctype html><meta charset="utf-8">'+link+BODY+script).encode()
            self.reply(body,'text/html',observe=True)
        elif service=='static' and path=='/assets/style.css':
            css=CSS
            if site.mode=='pixel' and self.path.endswith('state=initial'):
                css+='#badge{margin-left:12px}'
            if site.mode=='extra-sheet' and self.path.endswith('state=print-state'):
                css+='@media print{body::after{display:block;break-before:page;content:"Unexpected second sheet"}}'
            self.reply(css.encode(),'text/css',observe=True)
        elif service=='sis' and path.startswith('/state/'):
            state=path.rsplit('/',1)[-1]
            self.reply(json.dumps({'id':state}).encode(),'application/json',observe=True)
        else:
            self.send_error(404)

    def reply(self,body,mime,*,observe=False):
        site=self.server
        self.send_response(200)
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Content-Type',mime)
        self.send_header('Cache-Control','no-store')
        self.send_header('Access-Control-Allow-Origin','*')
        if observe:
            identity=site.member.copy()
            if site.mode=='wrong-instance' and self.path=='/state/key-state':
                identity['instance']='e'*64
            if site.mode=='wrong-button-instance' and self.path=='/state/after-review':
                identity['instance']='e'*64
            payload=json.dumps({'identity':identity,'url':site.origin+self.path,'status':200,'body_sha256':digest(body),
                                'response_sequence':len(site.hits)},sort_keys=True,separators=(',',':'))
            signature=hmac.new(KEYS[site.member['service']].encode(),payload.encode(),'sha256').hexdigest()
            self.send_header('X-Fixture-Receipt',payload)
            self.send_header('X-Fixture-Signature',signature)
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(importlib.util.find_spec('playwright'), "requires Gargli's Chromium design extra")
class DeployedRequiredStates(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        for dirname in ('reference','product','checks'):
            (self.root/dirname).mkdir()
        ref=self.root/'reference/form.html'
        product=self.root/'product/form.html'
        ref.write_text(REFERENCE)
        product.write_text(REFERENCE)
        (self.root/'brief.txt').write_text('Implement the reviewed forms.')
        (self.root/'checks/collect.py').write_text(COLLECTOR)
        self.servers={}
        for member in KEYS:
            srv=ThreadingHTTPServer(('127.0.0.1',0),FixtureHTTP)
            self.addCleanup(srv.server_close)
            th=Thread(target=srv.serve_forever,kwargs={'poll_interval':.02},daemon=True)
            th.start()
            self.addCleanup(th.join)
            self.addCleanup(srv.shutdown)
            srv.origin='http://127.0.0.1:'+str(srv.server_port)
            srv.hits=[]
            srv.mode='complete'
            self.servers[member]=srv
        origins={k:v.origin for k,v in self.servers.items()}
        self.assertEqual(len(set(origins.values())),3)
        target=inputs.inventory(self.root,['product'])
        members={k:dict(service=k,environment='dev',deployment=digest((k+'-build').encode()),
                        snapshot=target if k=='static' else digest((k+'-source').encode())) for k in KEYS}
        members['sis'].update(deployment_kind='docker-compose-image-config',instance='7'*64)
        for k,srv in self.servers.items():
            srv.member=copy.deepcopy(members[k])
            srv.origins=origins
        (self.root/'checks/endpoints.json').write_text(json.dumps({'origins':origins,'test_keys':KEYS}))
        def route(k,path,role):
            return {'member':k,'origin':origins[k],'path':path,'resource_types':[role]}
        routes={'asset':route('static','/assets/style.css','stylesheet')}
        required={}
        screen={'region':'body','reference':'reference/form.html','target':'product/form.html',
                'reference_selector':'body','target_selector':'body','viewport':{'width':1280,'height':800},
                'max_changed_fraction':0,'geometry_tolerance_px':0}
        cases=[]
        self.kinds={'initial':'screen','key-state':'keyboard','print-state':'a4','independent':'screen'}
        for key in self.kinds:
            cases.append(dict(screen,id=key,state=key))
            routes[key+'-page']=route('cms','/screen/'+key,'document')
            routes[key+'-data']=route('sis','/state/'+key,'fetch')
            required[key]=[key+'-page','asset'] if key=='independent' else [key+'-page','asset',key+'-data']
        self.manifest={'regions':[{'id':'body','label':'Application','aliases':[]}],'cases':cases,
                       'requirements':[{'id':'APPLICATION','states':[{'case':'initial','kind':'screen'},
                           {'case':'key-state','kind':'keyboard','keys':['Tab','Enter']},{'case':'print-state','kind':'a4'}]},
                                       {'id':'INDEPENDENT','states':[{'case':'independent','kind':'screen'}]}]}
        self.binding={'environment':'dev','probe_timeout_seconds':5,'component_set':
                      {'target_snapshot':target,'members':members,'routes':routes,'required_routes':required}}
        self.checker={'version':'1','format':'cases-json','target_mode':'external-service','timeout_seconds':120,
                      'service_binding':self.binding,'argv':[sys.executable,'-I','-B','checks/collect.py',
                                                             str(Path(__file__).resolve().parents[1]),'complete']}
        self.conf={'root':'.','environment':'dev','project_scope':'ui','task':'deployed-states',
                   'baseline':['reference','brief.txt','checks','manifest.json'],'target':['product'],
                   'design':{'request':'brief.txt','manifest':'manifest.json','external_checker':'live'},
                   'checkers':{'live':self.checker}}

    def run_qa(self,mode,*,paper=False):
        definition=self.binding['component_set']
        if mode in ('reviewed-notice','wrong-notice'):
            from gargli.design_state_service import request_fingerprint
            url=self.servers['cms'].origin+'/screen/key-state?notice=correct'
            definition['required_requests']={'key-state':{'key-state-page':[request_fingerprint('GET',url)]}}
        if mode in ('popup','wrong-popup'):
            definition['routes']['print-opener']={'origin':self.servers['cms'].origin,'path':'/preview',
                                                  'member':'cms','resource_types':['document']}
            definition['required_routes']['print-state'].append('print-opener')
        if not paper:
            self.manifest['requirements'][0]['states'].pop()
            self.manifest['cases']=[c for c in self.manifest['cases'] if c['id']!='print-state']
            del self.binding['component_set']['required_routes']['print-state']
        for srv in self.servers.values():
            srv.mode=mode
        self.checker['argv'][-1]=mode
        (self.root/'manifest.json').write_text(json.dumps(self.manifest))
        config=self.root/'gargli.json'
        config.write_text(json.dumps(self.conf))
        session=ToolSession(config)
        initial=session.call('gargli_register',{'checklist':{'request':'Implement the application','include':['forms'],
                                                            'exclude':[],'items':[]}})
        self.assertEqual(initial['items'],2)
        run=session.call('gargli_submit',{'request_id':'deployed-probe','contract':initial['contract'],
                                         'snapshot':initial['snapshot']})
        rows={r['id']:r for r in run['result']['items']}
        self.assertEqual(set(rows),{'APPLICATION','INDEPENDENT'})
        self.assertEqual(session.call('gargli_status',{'run_id':run['run_id']})['result'],run['result'])
        audit=run['result']['receipts']['live']['service_binding']
        return run,rows,audit

    def test_three_separate_origins_and_real_keyboard_on_same_requirement(self):
        run,rows,audit=self.run_qa('complete')
        self.assertEqual(run['current_verdict'],'PASSED',rows)
        self.assertEqual([(s['case'],s['status']) for s in rows['APPLICATION']['state_results']],
                         [('initial','PASS'),('key-state','PASS')])
        self.assertEqual(rows['APPLICATION']['state_results'][1]['different_key_steps'],[])
        used=set()
        for state in rows['APPLICATION']['state_results'] + rows['INDEPENDENT']['state_results']:
            observed=state['deployment_observation']
            required=self.binding['component_set']['required_routes'][state['case']]
            self.assertEqual({r['route'] for r in observed['responses']},set(required))
            self.assertEqual(observed['response_count'],len(required))
            self.assertEqual(observed['document_url_sha256'],digest(
                (self.servers['cms'].origin+'/screen/'+state['case']).encode()))
            for response in observed['responses']:
                expected=self.binding['component_set']['routes'][response['route']]
                self.assertEqual((response['member'],response['method'],response['status']),
                                 (expected['member'],'GET',200))
                self.assertNotIn(response['receipt_sha256'],used)
                used.add(response['receipt_sha256'])
            self.assertNotIn('http://',json.dumps(observed))

        for srv in self.servers.values():
            self.assertEqual(srv.hits.count('/identity'),2)
        self.assertEqual(set(audit['before']['members']),set(KEYS))
        self.assertEqual(audit['before'],audit['after'])

    def reviewed_button_run(self, mode):
        side={'selector':'button','position':1,'role':'button','name':'Review','visible_text':'Review',
              'kind':'activate','key':'Enter','outcome':{'selector':'#detail','before':None,'after':'Approved'}}
        self.manifest['control_contracts']=[{'id':'open-review','parent':'APPLICATION','case':'initial',
            'reference_sha256':digest((self.root/'reference/form.html').read_bytes()),
            'reference':side,'target':{**side,'name':'Open review'}}]
        components=self.binding['component_set']
        components['routes']['after-review']={'member':'sis','origin':self.servers['sis'].origin,
                                              'path':'/state/after-review','resource_types':['fetch']}
        components['required_routes']['initial'].append('after-review')
        if mode in ('reviewed-button-popup','wrong-button-popup','swapped-button-popup'):
            components['routes']['opener']={'member':'cms','origin':self.servers['cms'].origin,
                                            'path':'/preview','resource_types':['document']}
            ordered=components['required_routes']['initial']
            ordered.insert(1 if mode=='swapped-button-popup' else 0,'opener')
        run,rows,audit=self.run_qa(mode)
        if mode not in ('wrong-button-popup','swapped-button-popup'):
            self.assertEqual(self.servers['sis'].hits.count('/state/after-review'),1)
        self.assertEqual(rows['INDEPENDENT']['status'],'PASS',(
            [(item['id'],item.get('state_results')) for item in rows.values()],audit))
        return run,rows['APPLICATION']['state_results'][0]

    def test_reviewed_activation_attributes_the_actual_responding_service(self):
        run,state=self.reviewed_button_run('reviewed-button')
        self.assertEqual(run['current_verdict'],'PASSED',state)
        self.assertEqual(state['status'],'PASS')
        observed=state['deployment_observation']['responses']
        self.assertIn(('after-review','sis'),{(r['route'],r['member']) for r in observed})

    def test_reviewed_activation_from_another_instance_cannot_certify_the_screen(self):
        _,state=self.reviewed_button_run('wrong-button-instance')
        self.assertEqual(state['status'],'UNVERIFIED',state)

    def test_reviewed_button_inside_preview_attributes_opener_popup_and_keyboard_response(self):
        _,state=self.reviewed_button_run('reviewed-button-popup')
        self.assertEqual((state['status'],state.get('changed_pixels')),('PASS',0),state)
        routes={r['route'] for r in state['deployment_observation']['responses']}
        self.assertTrue({'opener','initial-page','after-review'} <= routes)

    def test_reviewed_button_in_popup_from_wrong_service_cannot_certify_screen(self):
        _,state=self.reviewed_button_run('wrong-button-popup')
        self.assertEqual(state['status'],'UNVERIFIED',state)

    def test_swapped_opener_and_preview_cannot_certify_the_right_pixels(self):
        _,state=self.reviewed_button_run('swapped-button-popup')
        self.assertEqual(state['status'],'UNVERIFIED',state)

    @unittest.skipUnless(all(pdf_tools_identity().values()), 'requires Poppler')
    def test_external_a4_contains_measured_page(self):
        run,rows,_=self.run_qa('complete',paper=True)
        self.assertEqual(run['current_verdict'],'PASSED',rows)
        page=rows['APPLICATION']['state_results'][2]['pages'][0]
        self.assertTrue(page['size_match'])
        self.assertEqual(page['reference_sha256'],page['current_sha256'])

    @unittest.skipUnless(all(pdf_tools_identity().values()), 'requires Poppler')
    def test_additional_page_fails_only_the_print_state_with_verified_responses(self):
        run,rows,audit=self.run_qa('extra-sheet',paper=True)
        self.assertEqual(run['current_verdict'],'CHANGES_REQUIRED',rows)
        self.assertEqual(rows['INDEPENDENT']['status'],'PASS')
        states=rows['APPLICATION']['state_results']
        self.assertEqual([state['status'] for state in states],['PASS','PASS','FAIL'])
        self.assertEqual(len(states[2]['pages']),2)
        self.assertIsNone(states[2]['pages'][1]['reference_sha256'])
        self.assertTrue(states[2]['pages'][1]['current_sha256'])
        self.assertEqual(audit['before']['reason'],audit['after']['reason'])

    @unittest.skipUnless(all(pdf_tools_identity().values()), 'requires Poppler')
    def test_print_popup_uses_both_browser_documents_and_bound_dependencies(self):
        run,rows,_=self.run_qa('popup',paper=True)
        self.assertEqual(run['current_verdict'],'PASSED',rows)
        print_state=rows['APPLICATION']['state_results'][2]
        self.assertEqual(print_state['status'],'PASS',print_state)
        responses=print_state['deployment_observation']['responses']
        self.assertEqual({r['route'] for r in responses if r['resource_type']=='document'},
                         {'print-state-page','print-opener'})
        self.assertEqual(print_state['pages'][0]['changed_fraction'],0)

    @unittest.skipUnless(all(pdf_tools_identity().values()), 'requires Poppler')
    def test_popup_on_unregistered_origin_cannot_certify_even_with_matching_pdf(self):
        _,rows,_=self.run_qa('wrong-popup',paper=True)
        self.assertEqual(rows['INDEPENDENT']['status'],'PASS')
        self.assertEqual([(s['case'],s['status']) for s in rows['APPLICATION']['state_results']],
                         [('initial','PASS'),('key-state','PASS'),('print-state','UNVERIFIED')])

    def test_measured_visual_defect_is_a_product_failure_even_when_local_build_matches(self):
        run,rows,_=self.run_qa('pixel')
        self.assertEqual(run['current_verdict'],'CHANGES_REQUIRED',rows)
        self.assertEqual(rows['INDEPENDENT']['status'],'PASS')
        states=rows['APPLICATION']['state_results']
        self.assertEqual([s['status'] for s in states],['FAIL','PASS'])
        self.assertGreater(states[0]['changed_pixels'],0)

    def test_roll_after_capture_invalidates_component_attestation(self):
        _,rows,audit=self.run_qa('rolled')
        self.assertEqual(audit['before']['reason'],'VERIFIED')
        self.assertEqual(audit['after']['members']['sis']['reason'],'MISMATCH')
        self.assertEqual(rows['APPLICATION']['status'],'UNVERIFIED',rows)
        self.assertEqual(rows['INDEPENDENT']['status'],'PASS',rows)

    def test_known_wrong_preprobe_stops_before_any_product_request(self):
        _,rows,audit=self.run_qa('wrong-before')
        self.assertEqual(audit['before']['members']['sis']['reason'],'MISMATCH')
        self.assertTrue(all(item['status']=='UNVERIFIED' for item in rows.values()),rows)
        self.assertIsNone(audit['after'])
        for srv in self.servers.values():
            self.assertEqual(srv.hits,['/identity'])

    def test_wrong_instance_blocks_only_the_children_using_that_response(self):
        self.assert_one_unverified('wrong-instance')

    def test_missing_child_does_not_certify_a_parent_or_hide_its_sibling(self):
        self.assert_one_unverified('omit')

    def test_local_document_cannot_certify_remote_workflow(self):
        self.assert_one_unverified('local-target')

    def test_previous_successful_screen_cannot_substitute_for_a_different_required_route(self):
        self.assert_one_unverified('earlier-state')

    def test_expected_query_is_eligible_on_the_shared_cms_route(self):
        run,rows,_=self.run_qa('reviewed-notice')
        self.assertEqual(run['current_verdict'],'PASSED',rows)

    def test_wrong_query_fails_attribution_even_when_role_page_and_pixels_match(self):
        self.assert_one_unverified('wrong-notice')

    def test_a_valid_packet_cannot_be_relabelled_for_a_second_child(self):
        self.assert_one_unverified('reuse')

    def assert_one_unverified(self,mode):
        _,rows,audit=self.run_qa(mode)
        self.assertEqual(rows['INDEPENDENT']['status'],'PASS',rows)
        self.assertEqual(rows['APPLICATION']['status'],'UNVERIFIED',rows)
        self.assertEqual([s['status'] for s in rows['APPLICATION']['state_results']],['PASS','UNVERIFIED'])
        self.assertTrue(all(audit[slot]['reason']=='VERIFIED' for slot in ('before','after')))
