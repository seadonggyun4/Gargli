"""Keep the actual CMS skip link operable while measuring the original business pixels."""
import importlib.util
import unittest
from unittest.mock import patch

from gargli import design_content
from gargli.design_browser import browser_session


VIEW = {"width":1280, "height":800}
CASE = {"viewport":VIEW, "content_surface":{"reference_selector":"main","preserve_regions":["skip"]}}
HOST = [{"region_id":"skip","reference_selector":"#skip"}]
HTML = """<!doctype html><style>body{margin:0}#skip{position:absolute;top:-40px;height:40px;
display:flex;background:#333;TRANSITION}main{margin-top:60px;width:500px;height:270px;background:white}
#skip a{color:white} EXTRA</style>
<div id="skip" style="opacity: .82"><a id="link" href="#content">Skip to content</a></div>
<main id="content"><button id="save">Save</button></main>
<script>window.changes=[];for(const e of ['transitionrun','transitionstart','transitioncancel','transitionend'])
document.getElementById('skip').addEventListener(e,event=>changes.push([event.type,event.propertyName]));
const sheet=new CSSStyleSheet();sheet.replaceSync('main{color:#123456}');document.adoptedStyleSheets=[sheet];
window.ownedSheet=sheet;</script>"""


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install the Chromium design extra")
class HostTransitionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.session=browser_session()
        cls.browser=cls.session.__enter__()
        cls.addClassCleanup(cls.session.__exit__,None,None,None)

    def page(self, transition="transition:all .5s ease", extra=""):
        page=self.browser.new_page(viewport=VIEW,device_scale_factor=1)
        self.addCleanup(page.close)
        page.set_content(HTML.replace("TRANSITION",transition).replace("EXTRA",extra))
        return page

    def capture(self, page):
        return design_content.capture(page,page.locator("main"),CASE,"reference",HOST,[],True,
                                      max_pixels=2000000,max_asset=3000000)

    def browser_state(self, page):
        return page.evaluate("""() => ({style:skip.getAttribute('style'), opacity:getComputedStyle(skip).opacity,
          transition:getComputedStyle(skip).transition,rect:skip.getBoundingClientRect().toJSON(),
          focus:document.activeElement.id,scroll:[scrollX,scrollY],
          sheets:document.adoptedStyleSheets.length,originalSheet:document.adoptedStyleSheets[0]===ownedSheet,
          hostAnimations:skip.getAnimations().length,events:changes.slice()})""")

    def hook_screenshot(self,page,after):
        """Inject a real page change at a known capture boundary, using no timed sleeps."""
        original=page.context.new_cdp_session
        def attach(target):
            session=original(target)
            send=session.send
            count=0
            def receive(method,params=None):
                nonlocal count
                reply=send(method,params)
                if method=="Page.captureScreenshot":
                    count+=1
                    after(count)
                return reply
            session.send=receive
            return session
        return patch.object(page.context,"new_cdp_session",attach)

    def test_offscreen_transition_preserves_original_pixels_link_focus_and_authored_style(self):
        results=[]
        for transition in ("", "transition:all .5s ease", "transition:opacity .5s .2s, color 2s"):
            with self.subTest(transition=transition):
                page=self.page(transition)
                page.keyboard.press("Tab")
                self.assertEqual(page.evaluate("document.activeElement.id"),"link")
                initial=self.browser_state(page)
                pixels,proof=self.capture(page)
                results.append(pixels)
                self.assertEqual(proof["clip"],{"x":0,"y":60,"width":500,"height":270})
                page.evaluate("() => new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
                self.assertEqual(self.browser_state(page),initial)
                page.keyboard.press("Enter")
                self.assertEqual(page.evaluate("location.hash"),"#content")
        self.assertEqual(len(set(results)),1)

    def test_existing_important_static_opacity_and_host_wrapping_multiple_nodes(self):
        page=self.page("",extra="#skip {opacity:.65!important}")
        page.evaluate("""() => {const copy=skip.cloneNode(true);copy.id='other';
          copy.removeAttribute('style');copy.querySelector('a').removeAttribute('id');
          copy.style.cssText='position:absolute;top:-50px';skip.after(copy);}""")
        regions=[dict(HOST[0],reference_selector="#skip, #other")]
        original=self.browser_state(page)
        _,proof=design_content.capture(page,page.locator("main"),CASE,"reference",regions,[],True,
                                       max_pixels=2000000,max_asset=3000000)
        self.assertEqual(proof["shell_presence"],{"skip":2})
        self.assertEqual(self.browser_state(page),original)

    def test_real_hit_interception_and_disjoint_painted_shadow_stay_unverified(self):
        for css,error in (("#skip{top:65px}","intercepts input"),
                          ("#skip{z-index:2;box-shadow:0 90px 4px red;pointer-events:none}","affected")):
            with self.subTest(css=css):
                page=self.page(extra=css)
                initial=self.browser_state(page)
                with self.assertRaisesRegex(design_content.SurfaceUnavailable,error):
                    self.capture(page)
                self.assertEqual(self.browser_state(page),initial)

    def test_focused_skip_link_over_content_remains_visible_and_intercepts_input(self):
        page=self.page(transition="transition:opacity .5s ease",extra="#skip:focus-within{top:65px}")
        page.keyboard.press("Tab")
        self.assertEqual(page.locator("#skip").bounding_box()["y"],65)
        initial=self.browser_state(page)
        with self.assertRaisesRegex(design_content.SurfaceUnavailable,"intercepts input"):
            self.capture(page)
        self.assertEqual(initial,self.browser_state(page))

    def test_capture_exception_removes_only_the_probe_and_preserves_existing_animations(self):
        page=self.page()
        page.keyboard.press("Tab")
        page.evaluate("""() => {window.ownedAnimation=save.animate([{color:'red'},{color:'green'}],
            {duration:10000,fill:'both'});ownedAnimation.pause();ownedAnimation.currentTime=4000;}""")
        initial=self.browser_state(page)
        def fail(count):
            if count == 2:
                self.assertEqual(page.locator("#skip").evaluate("e=>getComputedStyle(e).opacity"),"0")
                self.assertEqual(page.evaluate("getComputedStyle(save).color"),"rgb(153, 51, 0)")
                raise RuntimeError("synthetic CDP capture failure")
        with self.hook_screenshot(page,fail), self.assertRaisesRegex(RuntimeError,"synthetic CDP"):
            self.capture(page)
        self.assertEqual(self.browser_state(page),initial)
        self.assertTrue(page.evaluate("save.getAnimations()[0]===ownedAnimation && ownedAnimation.currentTime===4000"))

    def test_running_author_opacity_transition_is_preserved_and_cannot_prove_a_stable_frame(self):
        page=self.page(transition="transition:opacity 30s linear")
        page.evaluate("""() => {getComputedStyle(skip).opacity;skip.style.opacity='.21';
          getComputedStyle(skip).opacity;window.authored=skip.getAnimations()[0];}""")
        self.assertTrue(page.evaluate("authored instanceof CSSTransition"))
        with self.assertRaisesRegex(design_content.SurfaceUnavailable,"opacity is changing"):
            self.capture(page)
        self.assertTrue(page.evaluate("skip.getAnimations()[0]===authored && authored.playState==='running'"))
        self.assertNotIn("transitioncancel",page.evaluate("changes.map(x=>x[0])"))

    def test_geometry_and_real_content_changes_during_measurement_do_not_get_erased(self):
        for scenario in ("host geometry", "final pixels"):
            with self.subTest(scenario=scenario):
                page=self.page(transition="transition:opacity .5s")
                def change(n):
                    if scenario=="host geometry" and n==1:
                        page.locator("#skip").evaluate("e=>e.style.left='12px'")
                    elif scenario=="final pixels" and n==2:
                        page.locator("main").evaluate("e=>e.style.background='tomato'")
                with self.hook_screenshot(page,change), self.assertRaises(design_content.SurfaceUnavailable):
                    self.capture(page)
                self.assertEqual(page.locator("#skip").evaluate("n=>n.getAnimations().length"),0)
                self.assertEqual(page.locator("#skip").evaluate("n=>getComputedStyle(n).opacity"),"0.82")
                if scenario=="host geometry":
                    self.assertEqual(page.locator("#skip").bounding_box()["x"],12)
                else:
                    self.assertEqual(page.locator("main").evaluate("n=>getComputedStyle(n).backgroundColor"),"rgb(255, 99, 71)")


if __name__ == "__main__":
    unittest.main()
