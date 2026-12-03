"""Viewport-fixed and document-flow geometry after a real Chromium action scroll."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

from gargli import design_browser


def dialog_page(depth=1080, *, position="fixed", top=60, height=38,
                wrapper="", shell_y=0, role="button", color="#eee"):
    return f"""<!doctype html><style>
    body {{margin:0}} main {{margin-top:{shell_y}px}}
    .trigger {{position:absolute;left:5px;top:{depth}px}}
    .wrapper {{{wrapper}}} .overlay {{position:{position};top:{top}px;left:12px}}
    .panel {{width:120px;height:{height}px;background:{color}}}
    </style><header>Shell</header><main><div class="wrapper"><div class="overlay" hidden>
    <div class="panel"><span role="{role}">Confirm</span></div></div></div></main>
    <button class="trigger" onclick="document.querySelector('.overlay').hidden=false">Open</button>"""


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install the optional design browser dependencies")
class RegionGeometry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        session = design_browser.browser_session()
        cls.browser = session.__enter__()
        cls.addClassCleanup(session.__exit__, None, None, None)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.case = dict(reference="reference.html", target="target.html",
                         reference_selector=".panel", target_selector=".panel", region="panel",
                         viewport={"width": 400, "height": 300},
                         actions=[dict(kind="click", reference_selector=".trigger", target_selector=".trigger")])

    def compare(self, reference, target, *, exclusions=()):
        for key, html in (("reference", reference), ("target", target)):
            (self.root / self.case[key]).write_text(html)
        return design_browser.compare(self.root, self.case, baseline=["reference.html"], target_roots=["target.html"],
                                      browser=self.browser, excluded_regions=exclusions)

    def test_action_scroll_does_not_move_overlay_or_its_descendant(self):
        for viewport, extra in (({"width": 640, "height": 400}, 42), ({"width": 390, "height": 360}, 78)):
            self.case["viewport"] = viewport
            for selector in (".overlay", ".panel"):
                with self.subTest(viewport=viewport, selector=selector):
                    self.case.update(reference_selector=selector, target_selector=selector)
                    row = self.compare(dialog_page(), dialog_page(1080 + extra))
                    self.assertEqual(row["code"], "DESIGN_MATCH", row)
                    self.assertEqual(row["visual_evidence"]["position_space"], {"reference":"viewport","current":"viewport"})

    def test_masked_main_offset_cannot_hide_viewport_movement(self):
        exclusions = [dict(reference_selector="header", target_selector="header")]
        row = self.compare(dialog_page(), dialog_page(1080, top=74, shell_y=14), exclusions=exclusions)
        self.assertEqual(row["status"], "FAIL", row)
        self.assertEqual(row["visual_evidence"]["repair_axes"]["geometry"]["current_minus_reference_px"], {"y": 14})
        row = self.compare(dialog_page(), dialog_page(1122, shell_y=14), exclusions=exclusions)
        self.assertEqual(row["code"], "DESIGN_MATCH", row)

    def test_fixed_coordinates_keep_pixel_extent_and_semantic_failures(self):
        for opts, axis in ((dict(top=89),"geometry"), (dict(height=47),"geometry"),
                           (dict(color="navy"),"pixels"), (dict(role="link"),"controls")):
            with self.subTest(opts=opts):
                row = self.compare(dialog_page(), dialog_page(1158, **opts))
                self.assertEqual(row["code"], "DESIGN_MISMATCH", row)
                ev = row["visual_evidence"]
                if axis == "pixels":
                    self.assertGreater(ev["changed_pixels"], 0)
                elif axis == "controls":
                    self.assertFalse(ev["controls_match"])
                else:
                    self.assertTrue(ev["repair_axes"]["geometry"]["current_minus_reference_px"])

    def test_document_anchored_fixed_and_ordinary_elements_keep_document_positions(self):
        for options in (dict(position="absolute"), dict(wrapper="transform:translate(0)"),
                        dict(wrapper="contain:paint;height:200px"), dict(wrapper="will-change:transform")):
            with self.subTest(options=options):
                row = self.compare(dialog_page(**options), dialog_page(1158, **options))
                self.assertEqual(row["code"], "DESIGN_MATCH", row)
                self.assertEqual(row["visual_evidence"]["position_space"], {"reference":"document","current":"document"})
                changed = self.compare(dialog_page(**options), dialog_page(1158, top=73, **options))
                self.assertEqual(changed["visual_evidence"]["repair_axes"]["geometry"]["current_minus_reference_px"],
                                 {"y":13})

    def test_top_layer_escapes_fixed_and_transformed_dom_ancestors(self):
        def scene(position, depth, shell_y):
            return f"""<!doctype html><style>
                main {{margin-top:{shell_y}px;transform:translate(0)}}
                .shell {{position:fixed;top:30px}}
                dialog {{position:{position};margin:0;top:60px;left:12px}}
                .trigger {{position:absolute;top:{depth}px}}
                </style><header>Shell</header><main><div class="shell">
                <dialog><div class="panel">Confirm</div></dialog></div></main>
                <button class="trigger" onclick="document.querySelector('dialog').showModal()">Open</button>"""
        exclusions = [dict(reference_selector="header", target_selector="header")]
        for position, space in (("fixed", "viewport"), ("absolute", "document")):
            with self.subTest(position=position):
                row = self.compare(scene(position, 1080, 0), scene(position, 1158, 26), exclusions=exclusions)
                self.assertEqual(row["code"], "DESIGN_MATCH", row)
                self.assertEqual(row["visual_evidence"]["position_space"], {"reference": space, "current": space})

    def test_fixed_descendant_of_transformed_fixed_parent_stays_viewport_anchored(self):
        options = dict(wrapper="position:fixed;top:8px;transform:translate(0)")
        row = self.compare(dialog_page(**options), dialog_page(1158, **options))
        self.assertEqual(row["code"], "DESIGN_MATCH", row)
        self.assertEqual(row["visual_evidence"]["position_space"], {"reference": "viewport", "current": "viewport"})

    def test_wholly_offscreen_fixed_boxes_cannot_certify_blank_or_unrelated_pixels(self):
        for top in (-200, 600):
            with self.subTest(top=top):
                row = self.compare(dialog_page(top=top), dialog_page(1158, top=top, color="navy"))
                self.assertEqual((row["status"], row["code"]), ("UNVERIFIED", "DESIGN_OFFSCREEN_UNVERIFIED"), row)
                self.assertEqual(row["visual_evidence"]["offscreen"], ["reference", "current"])
                self.assertNotIn("progress_metrics", row)
        misplaced = self.compare(dialog_page(), dialog_page(1158, top=600))
        self.assertEqual(misplaced["status"], "FAIL", misplaced)
        self.assertEqual(misplaced["visual_evidence"]["current_minus_reference_px"]["y"], 540)

    def test_incomparable_position_cannot_pass_or_hide_independent_size_failure(self):
        # Both clipped PNGs match, even though the two anchors use different coordinate spaces.
        target = dialog_page(position="absolute")
        row = self.compare(dialog_page(), target)
        self.assertEqual((row["status"], row["code"]), ("UNVERIFIED", "DESIGN_POSITION_UNVERIFIED"), row)
        self.assertNotIn("progress_metrics", row)
        row = self.compare(dialog_page(), dialog_page(position="absolute", height=48))
        self.assertEqual(row["status"], "FAIL", row)
        axes = row["visual_evidence"]["repair_axes"]["geometry"]["current_minus_reference_px"]
        self.assertNotIn("y", axes)
        self.assertEqual(axes["height"], 10)
