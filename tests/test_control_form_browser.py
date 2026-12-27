"""Independent browser evidence for editable fields and nested vs sibling actions."""
import hashlib
import importlib.util
import unittest

import test_reviewed_control_flow as reviewed


def page(target):
    number = 'type=number aria-label="Sort order"' if target else 'type=text'
    field = 'list=tools aria-label="Item"' if target else ''
    toggle = ('<button id=toggle type=button aria-label="Coverage" aria-pressed=false>Tag</button>'
              '<button id=remove type=button aria-label="Remove item">Remove</button>') if target else (
              '<span id=toggle role=button aria-label="Option">Tag<a id=remove href="#">Remove</a></span>')
    return f"""<!doctype html><meta charset=utf-8><style>
*{{box-sizing:border-box}}body{{margin:0}}main{{background:white;padding:12px}}
input,button,a,span{{font:14px Arial;color:#222}}input{{width:60px;height:24px;appearance:textfield}}
input::-webkit-inner-spin-button,input::-webkit-calendar-picker-indicator{{display:none}}
#holders{{position:relative;height:30px;width:230px}}
#toggle,#remove{{display:block;position:absolute;top:0;left:0;border:1px solid #ccc;
padding:0;text-align:center;background:white;text-decoration:none;width:65px;height:22px;line-height:20px}}
#remove{{left:80px}}#toggle > #remove{{top:-1px;left:79px}}button{{border-radius:0}}</style>
<main><input id=num value=2 {number}><input id=name placeholder=Tool value=Saw {field}>
<datalist id=tools><option value=Drill></datalist><div id=holders>{toggle}</div>
<output id=status>Off</output><ul><li>One</li><li id=item>Two</li></ul></main>
<script>const toggle=document.getElementById('toggle'),remove=document.getElementById('remove');
toggle.onclick=()=>{{let o=document.querySelector('output');o.textContent=o.textContent==='Off'?'On':'Off';
if(toggle.hasAttribute('aria-pressed'))toggle.setAttribute('aria-pressed',String(o.textContent==='On'));}};
remove.onclick=e=>{{e.preventDefault();e.stopPropagation();document.querySelector('#item').remove();}};</script>"""


def side(target):
    def control(key,ordinal,role,name,*,text='',value=None,placeholder=None,tabbable=True,pressed=None,parent=None):
        return dict(id=key,selector='#'+key,position=ordinal,role=role,name=name,visible_text=text,
                    value=value,placeholder=placeholder,disabled=False,tabbable=tabbable,pressed=pressed,parent=parent)
    controls=[control('num',1,'spinbutton' if target else 'textbox','Sort order' if target else '',value='2'),
              control('name',2,'combobox' if target else 'textbox','Item' if target else 'Tool',value='Saw',placeholder='Tool'),
              control('toggle',3,'button','Coverage' if target else 'Option',
                      text='Tag' if target else 'Tag\nRemove',tabbable=target,pressed=False if target else None),
              control('remove',4,'button' if target else 'link','Remove item' if target else 'Remove',
                      text='Remove',parent=None if target else 'toggle')]
    if target:
        controls[-1]['sibling']='toggle'

    def step(control_id,act,prop,sel,before,after,**kwargs):
        return dict(control=control_id,action=act,expect=[dict(selector=sel,property=prop,before=before,after=after)],**kwargs)
    steps=[step('num','fill','value','#num','2','4',text='4'),
           step('name','fill','value','#name','Saw','Drill',text='Drill')]
    for before,after,key in [('Off','On','Space'),('On','Off','Enter')]:
        steps.append(step('toggle','press' if target else 'click','text','#status',before,after,
                          **({'key':key} if target else {})))
        if target:
            steps[-1]['expect'].append(dict(selector='#toggle',property='pressed',before=before=='On',after=after=='On'))
    steps.append(step('remove','press' if target else 'click','texts','ul li',['One','Two'],['One'],
                      **({'key':'Space'} if target else {})))
    return {'controls':controls,'steps':steps}


@unittest.skipUnless(importlib.util.find_spec("playwright"), "requires Chromium")
class FormBrowser(unittest.TestCase):
    def test_native_field_types_and_nested_actions_are_proved_separately(self):
        from playwright.sync_api import sync_playwright
        fixture=reviewed.ReviewedControlFlow()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.ref.write_text(page(False))
        fixture.f.manifest.pop('control_contracts',None)
        fixture.f.manifest['form_contracts']=[dict(id='edit',parent='screen',case='initial',
            reference_sha256=hashlib.sha256(fixture.ref.read_bytes()).hexdigest(),reference=side(False),target=side(True))]
        fixture.save()
        correct=page(True)
        variants={
            'complete':(correct,'PASS'),
            'wrong target hierarchy':(correct.replace('<button id=remove', '<div><button id=remove').replace(
                'Remove</button></div>','Remove</button></div></div>'),'FAIL'),
            'reversed sequential focus':(correct.replace('id=num value=2','id=num tabindex=2 value=2').replace(
                'id=name placeholder','id=name tabindex=1 placeholder'),'FAIL'),
            'pointer only':(correct.replace("remove.onclick=e=>", "remove.onkeydown=e=>e.preventDefault(); remove.onclick=e=>"),'FAIL'),
            'wrong list':(correct.replace("document.querySelector('#item').remove()", "document.querySelector('li').remove()"),'FAIL'),
            'missing control':(correct.replace('id=remove type=button','id=missing type=button'),'UNVERIFIED'),
        }
        with sync_playwright() as playwright:
            browser=playwright.chromium.launch()
            try:
                for name,(html,status) in variants.items():
                    with self.subTest(name=name):
                        fixture.target.write_text(html)
                        # Capture failure is precisely what an adapter maps to an
                        # unverified state. Do not issue any substitute click.
                        if status=='UNVERIFIED':
                            with self.assertRaisesRegex(ValueError,'missing|ambiguous'):
                                fixture.observe(browser)
                            continue
                        state=fixture.observe(browser)
                        self.assertEqual(state['changed_pixels'],0,state)
                        self.assertEqual(state['status'],status,state)
            finally:
                browser.close()

    def test_twenty_eight_slots_and_two_disabled_fields(self):
        from playwright.sync_api import sync_playwright
        fixture=reviewed.ReviewedControlFlow()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fields=[]
        controls=[]
        steps=[]
        for i in range(28):
            name=f"field-{i+1}"
            disabled=i in {9,19}
            fields.append(f'<input id="{name}" aria-label="{name}" value="1"'
                          + (" disabled" if disabled else "") + ">")
            controls.append(dict(id=name,selector="#"+name,position=i+1,role="textbox",name=name,
                visible_text="",placeholder=None,value="1",disabled=disabled,tabbable=not disabled,
                pressed=None,parent=None))
            if not disabled:
                steps.append(dict(control=name,action="fill",text="2",
                    expect=[dict(selector="#"+name,property="value",before="1",after="2")]))
        html="<!doctype html><meta charset=utf-8><main>"+"".join(fields)+"</main>"
        fixture.ref.write_text(html)
        fixture.target.write_text(html)
        fixture.f.manifest.pop("control_contracts",None)
        expected=dict(controls=controls,steps=steps)
        fixture.f.manifest["form_contracts"]=[dict(id="edit",parent="screen",case="initial",
            reference_sha256=hashlib.sha256(fixture.ref.read_bytes()).hexdigest(),reference=expected,target=expected)]
        fixture.save()
        with sync_playwright() as playwright:
            browser=playwright.chromium.launch()
            try:
                result=fixture.observe(browser)
            finally:
                browser.close()
        self.assertEqual((result["status"],result.get("changed_pixels")),("PASS",0),result)


class FormSourceBinding(unittest.TestCase):
    def test_one_existing_child_with_an_immutable_form_source(self):
        from test_gargli_required_state_scope import RequiredStateScopeTests
        from test_reviewed_control_scope import ReviewedControlScopeTests

        fixture=RequiredStateScopeTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        source=fixture.root/"reference/form.html"
        row=dict(id="group-editor",parent="M4-FORM",case="closed-case",
                 reference_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                 reference=side(False),target=side(True))
        fixture.manifest["form_contracts"]=[row]
        scope=fixture.compile()
        self.assertEqual([i["id"] for i in scope["items"]],["M4-FORM"])
        self.assertEqual(scope["cases"][0]["form_contract"],row)
        cases=({"case":"open-case"},{"case":"missing-case"},{"parent":"other"},{"reference_sha256":"0"*64})
        for change in cases:
            with self.subTest(change=change),self.assertRaises(ValueError):
                fixture.compile(dict(fixture.manifest,form_contracts=[row|change]))
        controls=ReviewedControlScopeTests()
        controls.setUp()
        self.addCleanup(controls.doCleanups)
        with self.assertRaisesRegex(ValueError,"two sets"):
            fixture.compile(dict(fixture.manifest,control_contracts=[controls.row]))
        source.write_text(source.read_text()+"<!-- changed -->")
        with self.assertRaisesRegex(ValueError,"SHA-256"):
            fixture.compile()
