import importlib.util
import json
import unittest

from gargli.design_styles import collect, differences


class StyleDifferenceTests(unittest.TestCase):
    def test_rounding_is_only_a_diagnostic_filter(self):
        ref = {"table": {"owner": "main", "css": {"offset-top": "6.2px"}}}
        actual = {"table": {"owner": "main", "css": {"offset-top": "6.65px"}}}
        self.assertEqual(differences(ref, actual), [])
        actual["table"]["css"]["offset-top"] = "16px"
        self.assertEqual(differences(ref, actual), [
            {"landmark":"table", "property":"offset-top", "reference":"6.2px", "current":"16px"}])


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install Gargli's design extra")
class ChromiumStyleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from gargli.design_browser import browser_session
        session = browser_session()
        cls.browser = session.__enter__()
        cls.addClassCleanup(session.__exit__, None, None, None)

    def sample(self, content, style=""):
        page = self.browser.new_page(viewport={"width": 800, "height": 500})
        try:
            page.set_content('<style>body,main{margin:0}h1{font-size:24px}'+style+'</style><main>'+content+'</main>')
            return collect(page.locator("main"))
        finally:
            page.close()

    def test_localizes_heading_size_spacing_color_without_collecting_input(self):
        content = ('<h1 id="secret-id" class="secret-css">Private name</h1>'
                   '<form><input value="confidential" aria-label="Private field"></form>')
        ref = self.sample(content)
        current = self.sample(content, 'main{padding:12px} h1{font-size:38px;color:rgb(200,20,20)}')
        ds = differences(ref, current)
        self.assertIn({"landmark":"heading-1","property":"font-size","reference":"24px","current":"38px"}, ds)
        self.assertIn({"landmark":"selected region","property":"padding-top","reference":"0px","current":"12px"}, ds)
        self.assertTrue(all(set(d) == {"landmark","property","reference","current"} for d in ds))
        for secret in ("secret-id","secret-css","Private name","confidential","Private field"):
            self.assertNotIn(secret, json.dumps([ref, current, ds]))

    def test_ambiguous_or_out_of_scope_elements_do_not_produce_measurements(self):
        content = ('<h1>A</h1><h1>B</h1><nav style="display:none"><button>Removed</button></nav>'
                   '<div style="overflow:hidden;height:0"><table><tr><td>Hidden</td></tr></table></div>')
        samples = self.sample(content)
        for kind in ("heading-1", "navigation", "button", "table"):
            self.assertNotIn(kind, samples)
        ref = self.sample('<form><h1>A</h1></form>')
        current = self.sample('<h1>A</h1>', 'h1{font-size:70px}')
        self.assertFalse(any(d["landmark"] == "heading-1" for d in differences(ref, current)))

    def test_diagnostic_budget_and_no_document_offset_for_host_shell(self):
        content = '<h1>A</h1><form><button>OK</button></form><table><tr><td>A</td></tr></table>'
        ref = self.sample(content)
        shift = self.sample(content, 'main{position:relative;top:40px}')
        self.assertEqual(differences(ref, shift), [])
        changed = self.sample(content, 'main{padding:30px;color:red} h1,form,button,table{'
                                      'font-weight:100;letter-spacing:4px;font-size:48px;padding:20px}')
        deltas = differences(ref, changed)
        self.assertEqual(len(deltas), 6)
        self.assertGreater(len({d["landmark"] for d in deltas}), 1)
        self.assertEqual(differences(ref, ref), [])
