"""Retain the host footprint and verify the entire business surface in Chromium."""
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from gargli import design_browser


def hosted(rail, *, width=1100, marker="red", sibling="", css="", body=""):
    return f"""<!doctype html><style>
      * {{box-sizing:border-box}} body {{margin:0}}
      .layout {{display:flex;min-width:{rail+width}px}}
      aside {{flex:0 0 {rail}px;height:160px;background:#ccc}}
      main {{position:relative;width:{width}px;height:160px;background:white}}
      .mark {{position:absolute;right:0;top:80px;width:4px;height:4px;background:{marker}}}
      {css}</style><div class="layout"><aside>Host</aside>
      <main>Content<button>Run</button><i class="mark"></i>{body}</main>
      {sibling}</div>"""


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install the design browser dependencies")
class HostContent(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        session = design_browser.browser_session()
        cls.browser = session.__enter__()
        cls.addClassCleanup(session.__exit__, None, None, None)

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.surface = dict(reference_selector="main", target_selector="main", preserve_regions=["host"])
        self.case = dict(reference="source.html", target="product.html", region="business",
                         reference_selector="body", target_selector="body", content_surface=self.surface,
                         viewport=dict(width=1280,height=800), geometry_tolerance_px=0, max_changed_fraction=0)
        self.excluded = [dict(reference_selector="aside",target_selector="aside",region_id="host",preserve_layout=True)]

    def compare(self, a, b):
        for name, body in ((self.case["reference"],a),(self.case["target"],b)):
            (self.root / name).write_text(body)
        return design_browser.compare(self.root,self.case,baseline=[self.case["reference"]],
                                      target_roots=[self.case["target"]],browser=self.browser,
                                      excluded_regions=self.excluded)

    def test_natural_origin_and_complete_right_edge(self):
        a, b = hosted(180), hosted(300)
        same = self.compare(a,b)
        self.assertEqual(same["status"],"PASS",same)
        self.assertEqual(same["visual_evidence"]["position_space"]["current"],"content")
        wrong = self.compare(a,hosted(300,marker="blue"))
        self.assertEqual(wrong["status"],"FAIL",wrong)
        self.assertEqual(wrong["visual_evidence"]["changed_pixels"],16)

    def test_width_and_internal_offset_still_matter(self):
        self.assertEqual(self.compare(hosted(180),hosted(300,width=1101))["status"],"FAIL")
        self.assertEqual(self.compare(hosted(180),hosted(300,css=".mark{right:1px}"))["status"],"FAIL")

    def test_uncovered_or_ambiguous_business_content_is_not_accepted(self):
        for extra in ("<button>Related work</button>","<img alt='logo' width=40 height=40>","<main>two</main>"):
            with self.subTest(extra=extra):
                row = self.compare(hosted(180),hosted(300,sibling=extra))
                self.assertEqual(row["status"],"UNVERIFIED",row)

    def test_shell_overlap_cannot_conceal_a_control(self):
        b=hosted(300,css="aside{position:relative;left:60px;z-index:2}")
        row=self.compare(hosted(180),b)
        self.assertEqual(row["status"],"UNVERIFIED",row)

    def test_missing_host_requires_a_reviewed_absence(self):
        solo = hosted(180).replace("<aside>Host</aside>","")
        self.assertEqual(self.compare(solo,hosted(300))["status"], "UNVERIFIED")
        self.surface["absent_regions"] = {"reference":["host"]}
        self.assertEqual(self.compare(solo,hosted(300))["status"], "PASS")
        self.assertEqual(self.compare(hosted(180),hosted(300))["status"], "UNVERIFIED")

    def test_transparent_flyout_can_intercept_input_beyond_host(self):
        css="aside::after{content:none} aside span{position:absolute;left:300px;top:0;width:80px;height:80px;z-index:9}"
        overlay=hosted(300,css=css).replace("<aside>Host</aside>","<aside>Host<span></span></aside>")
        self.assertEqual(self.compare(hosted(180),overlay)["status"], "UNVERIFIED")

    def test_fractional_document_bottom_includes_last_row(self):
        css="body,main,aside{height:850.25px}"
        row=self.compare(hosted(180,css=css),hosted(300,css=css))
        self.assertEqual(row["status"],"PASS",row)
        self.assertEqual(row["visual_evidence"]["viewport"]["height"],851)

    def test_host_shadow_from_outside_the_business_rect(self):
        css = "aside{position:relative;z-index:1;box-shadow:12px 0 red}"
        result = self.compare(hosted(180), hosted(300, css=css))
        self.assertEqual(result["status"], "UNVERIFIED", result)

    def test_full_capture_cannot_drop_overflowing_business_content(self):
        css = "main button{position:absolute;left:100%}"
        result = self.compare(hosted(180, css=css), hosted(300, css=css))
        self.assertEqual(result["status"], "UNVERIFIED", result)
