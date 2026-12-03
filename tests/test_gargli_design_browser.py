"""Actual Chromium exercises against paired fixtures rendered with a frozen environment."""
import base64
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest

from gargli import png, visual
from gargli.design_browser import browser_session, compare, validate_options


def page(*, header=True, style="", body=None):
    header = '<header><button>CMS account</button></header>' if header else ""
    content = body if body is not None else '<p>Applications</p><button>Register</button>'
    return (f'<!doctype html><meta charset="utf-8"><style>*{{box-sizing:border-box}}'
            f'body{{margin:0}}header{{height:70px;background:navy}}main{{padding:20px}}'
            f'{style}</style>{header}<main>{content}</main>')


class DesignOptionsTests(unittest.TestCase):
    def test_invalid_bounds_and_selectors(self):
        for value in (-1, True, float("nan"), 1):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_options({"max_changed_fraction": value})
        with self.assertRaises(ValueError):
            validate_options({"actions": [{"kind": "fill", "reference_selector": "#id", "target_selector": "#id"}]})
        with self.assertRaises(ValueError):
            validate_options({"actions": [{"kind": "eval", "reference_selector": "#id", "target_selector": "#id"}]})


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install the optional design browser dependencies")
class DesignBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.session = browser_session()
        cls.browser = cls.session.__enter__()
        cls.addClassCleanup(cls.session.__exit__, None, None, None)

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        for name in ("reference", "product"):
            (self.root / name).mkdir()
            (self.root / name / "index.html").write_text(page())
        self.case = {"reference": "reference/index.html", "target": "product/index.html",
                     "reference_selector": "main", "target_selector": "main", "region": "content",
                     "viewport": {"width": 480, "height": 360}}
        self.exclude = [{"reference_selector": "header", "target_selector": "header"}]

    def measure(self, exclude=(), preview_budget=None):
        return compare(self.root, self.case, excluded_regions=exclude,
                       baseline=["reference"], target_roots=["product"], browser=self.browser, preview_budget=preview_budget)

    def write_product(self, body):
        (self.root / self.case["target"]).write_text(body)

    def test_shell_exclusion_and_body_repair(self):
        self.write_product(page(header=False))
        self.assertEqual(self.measure()["status"], "FAIL")
        self.assertEqual(self.measure(self.exclude)["status"], "PASS")
        self.write_product(page(header=False, style="main{color:red}"))
        broken = self.measure(self.exclude)
        self.assertEqual(broken["code"], "DESIGN_MISMATCH", broken)
        self.assertGreater(broken["visual_evidence"]["changed_pixels"], 0)
        self.assertIn("bbox", broken["visual_evidence"])
        self.write_product(page(header=False))
        self.assertEqual(self.measure(self.exclude)["code"], "DESIGN_MATCH")

    def test_render_failure_targets_the_product_only_with_reference_and_network_evidence(self):
        error = '<script src="app.js"></script>'
        (self.root / "product/app.js").write_text("throw new TypeError('private synthetic user record')")
        for html in ('<div id="root"></div>', '<main style="min-height:160px"><div id="root"></div></main>'):
            with self.subTest(html=html):
                self.write_product(html + error)
                row = self.measure()
                self.assertEqual((row["status"],row["code"]), ("FAIL","DESIGN_TARGET_RENDER_FAILED"), row)
                self.assertIn("TypeError", row["observed"])
                self.assertIn("app.js:1:", row["observed"])
                self.assertNotIn("private synthetic", str(row))
        # An unrelated uncaught error while the intended UI renders is not
        # conclusive evidence that this retained region failed.
        self.write_product(page() + error)
        self.assertEqual(self.measure()["status"], "UNVERIFIED")
        # Known blocked or missing assets invalidate product attribution.
        self.write_product('<div id="root"></div><script src="missing.js"></script>' + error)
        self.assertEqual(self.measure()["status"], "UNVERIFIED")
        self.write_product(page())
        (self.root / "reference/index.html").write_text(page() + "<script>throw new Error('oops')</script>")
        self.assertEqual(self.measure()["status"], "UNVERIFIED")

    def test_click_state_and_identical_pixels_with_incorrect_control_semantics(self):
        body = '<button onclick="this.setAttribute(\'aria-pressed\',\'true\')">Toggle</button>'
        (self.root / "reference/index.html").write_text(page(body=body))
        self.write_product(page(body='<button>Toggle</button>'))
        self.case["actions"] = [{"kind": "click", "reference_selector": "main button",
                                 "target_selector": "main button"}]
        result = self.measure(preview_budget=visual.PreviewBudget())
        self.assertEqual(result["status"], "FAIL", result)
        evidence = result["visual_evidence"]
        self.assertEqual(set(evidence["previews"]), {"reference", "current", "diff"})
        axes = evidence["repair_axes"]
        self.assertEqual(axes["geometry"]["current_minus_reference_px"], {})
        self.assertTrue(axes["pixels"]["within_tolerance"])
        control = axes["controls"]["first_differing_position"]
        self.assertEqual(control["position"], 1)
        self.assertEqual(control["changed_states"], ["pressed"])
        self.assertGreater(control["current"]["bounds"]["width"], 0)
        self.assertEqual(result["progress_metrics"]["changed_fraction"]["value"], 0)
        self.assertIn("Control comparison failed", result["observed"])

    def test_first_visible_table_structure_control_name_and_extent_differences(self):
        def contents(span, label=""):
            return (f'<table><tr><th colspan="{span}">Public heading</th></tr>'
                    '<tr><td>A</td><td>B</td></tr></table>'
                    f'<input {label} value="private-field-value">')
        (self.root / "reference/index.html").write_text(page(body=contents(2)))
        self.write_product(page(body=contents(1, 'aria-label="private-field-name"'),
                                style="main {padding-bottom:57px}"))
        result = self.measure()
        self.assertEqual(result["code"], "DESIGN_MISMATCH")
        axes = result["visual_evidence"]["repair_axes"]
        self.assertEqual(axes["table_structure"]["first_differing_table"],
                         {"table": 1, "row": 1, "cell": 1, "colspan": [2, 1]})
        self.assertGreater(axes["geometry"]["current_minus_reference_px"]["height"], 0)
        self.assertGreater(axes["pixels"]["unmatched_extent_pixels"], 0)
        controls = axes["controls"]
        self.assertTrue(controls["match"])
        self.assertEqual(controls["name_additions"], {"count": 1, "positions": [1]})
        self.assertNotIn("first_differing_position", controls)
        self.assertNotIn("private-field-", str(result))

    def paired_controls(self, reference, product, *, product_css=""):
        (self.root / self.case["reference"]).write_text(page(body=reference))
        self.write_product(page(body=product, style=product_css))
        return self.measure()

    def test_an_accessible_name_addition_preserves_the_verified_control(self):
        unnamed = '<input id="street" value="private-field-value">'
        named = '<input id="street" aria-label="private-field-name" value="private-field-value">'
        for reference, product in ((unnamed, unnamed), (named, named)):
            with self.subTest(exact=True, named=reference == named):
                prior_pass = self.paired_controls(reference, product)
                self.assertEqual(prior_pass["code"], "DESIGN_MATCH")
        result = self.paired_controls(unnamed, named)
        self.assertEqual(result["code"], "DESIGN_MATCH", result["observed"])
        v = result["visual_evidence"]
        self.assertEqual(v["changed_pixels"], 0)
        self.assertTrue(v["controls_match"])
        self.assertTrue(v["geometry_within_tolerance"])
        comparison = v["control_comparison"]
        self.assertEqual(comparison["name_additions"], {"count": 1, "positions": [1]})
        self.assertNotIn("first_differing_position", comparison)
        self.assertEqual(comparison["declared_actions_observed"], 0)
        self.assertNotIn("private-field-", str(result))

    def test_first_name_enrichment_does_not_hide_a_later_control_error(self):
        leading = '<input id="street">'
        improved = '<input id="street" aria-label="private-street-name">'
        action = '<span role="button" tabindex="0" aria-label="private-confirm">+</span>'
        for change in (
            action.replace('role="button"', 'role="link"'),
            action.replace('aria-label="private-confirm"', 'aria-label="private-cancel"'),
            action.replace(' aria-label="private-confirm"', ''),
            action.replace('tabindex="0"', 'tabindex="0" aria-disabled="true"'),
        ):
            with self.subTest(change=change):
                result = self.paired_controls(leading + action, improved + change)
                self.assertEqual(result["code"], "DESIGN_MISMATCH", result["observed"])
                v = result["visual_evidence"]
                self.assertEqual(v["changed_pixels"], 0)
                self.assertFalse(v["controls_match"])
                c = v["repair_axes"]["controls"]
                self.assertEqual(c["first_differing_position"]["position"], 2)
                self.assertEqual(c["name_additions"]["positions"], [1])
                self.assertNotIn("private-", str(result))

    def test_existing_name_from_placeholder_and_long_names_are_not_optional(self):
        for before, after in (
            ('<input aria-label="Shelf">', '<input>'),
            ('<input aria-label="Shelf">', '<input aria-label="Room">'),
            ('<input placeholder="Postal code">', '<input placeholder="Postal code" aria-label="Phone">'),
            ('<input aria-label="' + 'a' * 260 + ' origin">',
             '<input aria-label="' + 'a' * 260 + ' destination">'),
        ):
            with self.subTest(source_length=len(before)):
                result = self.paired_controls(before, after)
                self.assertEqual(result["status"], "FAIL", result["observed"])
                self.assertEqual(result["visual_evidence"]["changed_pixels"], 0)
                self.assertFalse(result["visual_evidence"]["controls_match"])
                self.assertNotIn("a" * 80, str(result))

    def test_same_role_native_purpose_and_link_destination_remain_different(self):
        for before, after, capability in (
            ('<input id="field" type="email">', '<input id="field" type="tel" aria-label="Contact">', 'input_kind'),
            ('<a id="details" href="review.html">Open</a>', '<a id="details" href="export.html">Open</a>', 'destination'),
        ):
            with self.subTest(control=before):
                result = self.paired_controls(before, after)
                self.assertEqual(result["code"], "DESIGN_MISMATCH", result["observed"])
                self.assertFalse(result["visual_evidence"]["controls_match"])
                difference = result["visual_evidence"]["control_comparison"]["first_differing_position"]
                self.assertIn(capability, difference["changed_capabilities"])

    def test_control_count_and_order_remain_required_after_an_enrichment(self):
        prefix = '<input id="query">'
        named = '<input id="query" aria-label="Query">'
        left = '<button aria-label="First">+</button>'
        right = '<button aria-label="Last">+</button>'
        for suffix, position in ((right + left, 2), (left, 3), (left + right + right, 4)):
            with self.subTest(suffix=suffix):
                row = self.paired_controls(prefix + left + right, named + suffix)
                self.assertEqual(row["code"], "DESIGN_MISMATCH", row["observed"])
                self.assertEqual(row["visual_evidence"]["repair_axes"]["controls"]
                                 ["first_differing_position"]["position"], position)

    def test_reordered_unnamed_inputs_keep_their_observable_identity(self):
        first = '<input id="origin" name="origin">'
        second = '<input id="destination" name="destination">'
        reordered = second.replace('>', ' aria-label="To">') + first.replace('>', ' aria-label="From">')
        row = self.paired_controls(first + second, reordered)
        self.assertEqual(row["code"], "DESIGN_MISMATCH", row["observed"])
        self.assertEqual(row["visual_evidence"]["changed_pixels"], 0)
        self.assertFalse(row["visual_evidence"]["controls_match"])
        # With the names left empty there is still a proven reorder.
        swapped = self.paired_controls(first + second, second + first)
        self.assertEqual(swapped["code"], "DESIGN_MISMATCH", swapped["observed"])
        self.assertFalse(swapped["visual_evidence"]["controls_match"])
        difference = row["visual_evidence"]["control_comparison"]["first_differing_position"]
        self.assertEqual(difference["difference"], "order")

    def test_enriched_form_button_keeps_its_submission_behavior(self):
        reference = '<form><button type="submit" id="action" style="width:60px;height:30px"></button></form>'
        inert = reference.replace('type="submit"', 'type="button" aria-label="Send"')
        row = self.paired_controls(reference, inert)
        self.assertEqual(row["code"], "DESIGN_MISMATCH", row["observed"])
        self.assertEqual(row["visual_evidence"]["changed_pixels"], 0)
        self.assertFalse(row["visual_evidence"]["controls_match"])
        # Submission semantics also differ when both controls have exactly the same name.
        named_submit = reference.replace('type="submit"', 'type="submit" aria-label="Send"')
        same_name = self.paired_controls(named_submit, inert)
        self.assertEqual(same_name["code"], "DESIGN_MISMATCH", same_name["observed"])
        self.assertFalse(same_name["visual_evidence"]["controls_match"])
        difference = same_name["visual_evidence"]["control_comparison"]["first_differing_position"]
        self.assertIn("button_action", difference["changed_capabilities"])

    def test_checked_action_observes_a_real_effect_without_clicking_unselected_controls(self):
        prefix = '<input id="query"><button id="other" onclick="throw Error()">Other</button>'
        named = prefix.replace('<input id="query">', '<input id="query" aria-label="Query">')
        base = '<button id="confirm" aria-pressed="false">Confirm</button>'
        toggles = '<button id="confirm" aria-pressed="false" onclick="this.ariaPressed=true">Confirm</button>'
        self.case["actions"] = [{"kind": "click", "reference_selector": "#confirm",
                                 "target_selector": "#confirm"}]
        good = self.paired_controls(prefix + toggles, named + toggles)
        self.assertEqual(good["code"], "DESIGN_MATCH", good["observed"])
        self.assertEqual(good["visual_evidence"]["control_comparison"]["declared_actions_observed"], 1)
        inert = self.paired_controls(prefix + toggles, named + base)
        self.assertEqual(inert["code"], "DESIGN_MISMATCH", inert["observed"])
        controls = inert["visual_evidence"]["repair_axes"]["controls"]
        self.assertEqual(controls["first_differing_position"]["position"], 3)
        self.assertIn("pressed", controls["first_differing_position"]["changed_states"])
        self.case["actions"][0]["reference_selector"] = "#absent"
        not_observed = self.paired_controls(prefix + toggles, named + base)
        self.assertEqual(not_observed["status"], "UNVERIFIED")

    def test_indistinguishable_slots_require_a_declared_action_to_check_their_handlers(self):
        toggle = '<button aria-pressed="false" onclick="this.ariaPressed=true"></button>'
        idle = '<button aria-pressed="false"></button>'
        reference = toggle + idle
        product = idle.replace('<button ', '<button aria-label="First" ') + toggle.replace(
            '<button ', '<button aria-label="Second" ')
        static = self.paired_controls(reference, product)
        self.assertEqual(static["code"], "DESIGN_MATCH", static["observed"])
        comparison = static["visual_evidence"]["control_comparison"]
        self.assertEqual(comparison["name_additions"]["positions"], [1, 2])
        self.assertEqual(comparison["declared_actions_observed"], 0)
        self.case["actions"] = [{"kind": "click", "reference_selector": "main button:first-child",
                                 "target_selector": "main button:first-child"}]
        observed = self.paired_controls(reference, product)
        self.assertEqual(observed["code"], "DESIGN_MISMATCH", observed["observed"])
        proof = observed["visual_evidence"]["control_comparison"]
        self.assertEqual(proof["declared_actions_observed"], 1)
        self.assertEqual(proof["first_differing_position"]["position"], 1)
        self.assertIn("pressed", proof["first_differing_position"]["changed_states"])

    def test_declared_fill_requires_the_observed_value_to_persist_without_disclosing_it(self):
        field = '<input id="code" style="color:transparent">'
        self.case["actions"] = [{"kind": "fill", "reference_selector": "#code", "target_selector": "#code",
                                 "value": "private-submitted-test-value"}]
        same = self.paired_controls(field, field)
        self.assertEqual(same["code"], "DESIGN_MATCH", same["observed"])
        reverts = field.replace("<input ", '<input oninput="this.value=String()" ')
        wrong = self.paired_controls(field, reverts)
        self.assertEqual(wrong["code"], "DESIGN_MISMATCH", wrong["observed"])
        v = wrong["visual_evidence"]
        self.assertEqual(v["changed_pixels"], 0)
        self.assertTrue(v["geometry_within_tolerance"])
        self.assertEqual(v["control_comparison"]["declared_action_mismatches"],
                         [{"action": 1, "kind": "fill", "changed": ["effect"]}])
        self.assertNotIn("private-submitted-test-value", str(wrong))
        self.assertNotIn("private-submitted-test-value", str(same))

    def test_declared_fill_compares_distinct_normalized_values_without_publishing_them(self):
        value = "private-typed-marker"
        self.case["actions"] = [{"kind": "fill", "reference_selector": "#code", "target_selector": "#code",
                                 "value": value}]
        def field(normalized):
            return ("""<input type="text" id="code" style="color:transparent" """
                    f"""oninput="this.value='{normalized}'">""")
        reference_value = "private-normalized-alpha"
        product_value = "private-normalized-bravo"
        same = self.paired_controls(field(reference_value), field(reference_value))
        self.assertEqual(same["code"], "DESIGN_MATCH", same["observed"])
        wrong = self.paired_controls(field(reference_value), field(product_value))
        self.assertEqual(wrong["code"], "DESIGN_MISMATCH", wrong["observed"])
        v = wrong["visual_evidence"]
        self.assertEqual(v["changed_pixels"], 0)
        self.assertTrue(v["geometry_within_tolerance"])
        self.assertEqual(v["control_comparison"]["declared_action_mismatches"],
                         [{"action": 1, "kind": "fill", "changed": ["effect"]}])
        for marker in (value, reference_value, product_value):
            digest = hashlib.sha256(marker.encode()).hexdigest()
            for result in (same, wrong):
                self.assertNotIn(marker, str(result))
                self.assertNotIn(digest, str(result))

    def test_declared_click_checks_navigation_even_when_destinations_look_identical(self):
        destination = page(body="<button>Finish</button>")
        for side in ("reference", "product"):
            for route in ("review.html", "archive.html"):
                (self.root / side / route).write_text(destination)
        self.case["actions"] = [{"kind": "click", "reference_selector": "#go", "target_selector": "#go"}]
        go = """<button id="go" onclick="location.assign('review.html')">Open</button>"""
        same = self.paired_controls(go, go)
        self.assertEqual(same["code"], "DESIGN_MATCH", same["observed"])
        wrong = self.paired_controls(go, go.replace("review.html", "archive.html"))
        self.assertEqual(wrong["code"], "DESIGN_MISMATCH", wrong["observed"])
        v = wrong["visual_evidence"]
        self.assertEqual(v["changed_pixels"], 0)
        self.assertTrue(v["geometry_within_tolerance"])
        self.assertEqual(v["control_comparison"]["declared_action_mismatches"],
                         [{"action": 1, "kind": "click", "changed": ["navigation"]}])

    def test_name_enrichment_cannot_waive_the_pixel_or_geometry_limit(self):
        self.case["max_changed_fraction"] = .01
        self.case["geometry_tolerance_px"] = 1
        control = '<input id="contact">'
        named = '<input id="contact" aria-label="Contact">'
        for css, wrong_axis in (("main{background:#789}", "pixels"),
                                ("main{transform:translateX(2px)}", "geometry")):
            with self.subTest(axis=wrong_axis):
                result = self.paired_controls(control, named, product_css=css)
                self.assertEqual(result["code"], "DESIGN_MISMATCH", result["observed"])
                v = result["visual_evidence"]
                self.assertTrue(v["controls_match"])
                self.assertEqual(v["threshold"]["maximum"], .01)
                if wrong_axis == "pixels":
                    self.assertGreater(v["threshold"]["observed"], .01)
                else:
                    self.assertFalse(v["geometry_within_tolerance"])
                    self.assertEqual(v["repair_axes"]["geometry"]["current_minus_reference_px"]["x"], 2)

    def test_selected_resources_only_and_local_frontend_assets(self):
        for name in ("reference", "product"):
            (self.root / name / "app.js").write_text("document.querySelector('main').textContent='Ready'")
            (self.root / name / "index.html").write_text(page(body="") + '<script src="/app.js"></script>')
        self.assertEqual(self.measure()["status"], "PASS")
        (self.root / "product" / "app.js").unlink()
        (self.root / "product" / "app.js").symlink_to(self.root / "reference" / "app.js")
        self.assertEqual(self.measure()["status"], "UNVERIFIED")
        self.write_product(page() + '<img src="https://not-local.invalid/a.png">')
        self.assertEqual(self.measure()["status"], "UNVERIFIED")

    def test_nested_routes_can_load_sibling_and_root_based_assets_only_from_their_own_site(self):
        body = ('<!doctype html><main>Page</main><link rel="stylesheet" href="../assets/theme.css">'
                '<script src="/assets/init.js"></script>')
        for side in ("reference", "product"):
            directory = self.root / side
            (directory / "screens").mkdir()
            (directory / "assets").mkdir()
            (directory / "screens/form.html").write_text(body)
            (directory / "assets/theme.css").write_text("main{color:red}")
            (directory / "assets/init.js").write_text(
                "if(location.pathname !== '/screens/form.html') throw Error('incorrect document mount')")
        self.case.update(reference="reference/screens/form.html", target="product/screens/form.html")
        self.assertEqual(self.measure()["status"], "PASS")
        (self.root / "product/assets/theme.css").write_text("main{color:blue}")
        self.assertEqual(self.measure()["status"], "FAIL")
        (self.root / "product/assets/init.js").unlink()
        self.assertEqual(self.measure()["status"], "UNVERIFIED")

    def test_absent_ambiguous_overlapping_and_oversize_regions(self):
        self.write_product('<b>No main landmark</b>')
        self.assertEqual(self.measure()["code"], "DESIGN_TARGET_MISSING")
        self.write_product('<main><div>No action</div></main>')
        self.case["actions"] = [{"kind":"click", "reference_selector":"main button", "target_selector":"main button"}]
        self.assertEqual(self.measure()["code"], "DESIGN_TARGET_MISSING")
        del self.case["actions"]
        for target in ('<main>A</main><main>B</main>',
                       '<main style="height:12000px">Too tall</main>'):
            with self.subTest(target=target):
                self.write_product(target)
                self.assertEqual(self.measure()["status"], "UNVERIFIED")
        self.write_product(page())
        self.assertEqual(self.measure([{"reference_selector": "body", "target_selector": "body"}])["status"],
                         "UNVERIFIED")

    def test_unique_visible_print_copy_is_selected_for_interaction_and_comparison(self):
        def sheet(hidden, on_click):
            return (f'<section class="paper" {hidden}><button class="print" '
                    f'onclick="{on_click}">Preview</button><span>Ready</span></section>')
        change = "this.nextElementSibling.textContent='Selected'"
        reference = page(body=sheet("hidden", "") + sheet("", change))
        (self.root / "reference/index.html").write_text(reference)
        self.case.update(reference_selector=".paper", target_selector=".paper", actions=[
            {"kind":"click", "reference_selector":".print", "target_selector":".print"}])
        self.write_product(page(body=sheet("hidden", change) * 3 + sheet("", change)))
        self.assertEqual(self.measure()["status"], "PASS")
        self.write_product(page(body=sheet("hidden", change) + sheet("", "")))
        self.assertEqual(self.measure()["code"], "DESIGN_MISMATCH")
        self.write_product(page(body=sheet("", change) * 2))
        ambiguous = self.measure()
        self.assertEqual(ambiguous["status"], "UNVERIFIED")
        self.assertIn("ambiguous", ambiguous["observed"])
        del self.case["actions"]
        self.write_product(page(body=sheet("hidden", change) * 2))
        self.assertEqual(self.measure()["code"], "DESIGN_TARGET_MISSING")
        self.write_product(page(body='<aside>' + sheet("", change) + '</aside>'))
        overlap = self.measure([{"reference_selector":".no-shell", "target_selector":"aside"}])
        self.assertEqual(overlap["status"], "UNVERIFIED")
        self.assertIn("excluded ancestor", overlap["observed"])

    def test_region_in_content_keeps_position_and_absent_mask_cannot_waive_geometry(self):
        self.case.update(reference_selector="main button", target_selector="main button")
        self.write_product(page(header=False, style="main button{margin-left:50px}"))
        self.assertEqual(self.measure(self.exclude)["status"], "FAIL")
        self.write_product(page(header=False))
        self.assertEqual(self.measure(self.exclude)["status"], "PASS")
        self.assertEqual(self.measure([{"reference_selector":".unused", "target_selector":".unused"}])["status"],
                         "FAIL")

    def test_full_height_crop_observes_content_below_viewport(self):
        (self.root / "reference/index.html").write_text(page(body='<div style="height:900px"></div><p>Below fold</p>'))
        self.write_product(page(body='<div style="height:900px"></div><p style="color:red">Below fold</p>'))
        result = self.measure(self.exclude)
        self.assertEqual(result["status"], "FAIL", result)
        self.assertGreater(result["visual_evidence"]["bbox"]["y"], 800)

    def test_preview_only_contains_retained_region_and_obeys_shared_budget(self):
        style = "header{background:rgb(253,51,119)}main{height:150px;background:white}"
        (self.root / "reference/index.html").write_text(page(style=style))
        self.write_product(page(style=style+"main{color:red}"))
        budget = visual.PreviewBudget()
        before = budget.remaining
        result = self.measure(self.exclude, budget)
        self.assertEqual(result["status"], "FAIL", result)
        self.assertLess(budget.remaining, before)
        previews = result["visual_evidence"]["previews"]
        self.assertEqual(set(previews), {"reference", "current", "diff"})
        for record in previews.values():
            image = png.parse(base64.b64decode(record["body"]),
                              {key:record[key] for key in ("width","height")})
            self.assertTrue(all(b"\xfd\x33\x77" not in row.cast("B").tobytes() for row in image.rgba_rows()))
        self.assertNotIn("previews", self.measure(self.exclude, visual.PreviewBudget(0))["visual_evidence"])

    def test_whole_document_includes_overflow_beyond_the_body_box(self):
        self.case.update(reference_selector="body", target_selector="body")
        position = "position:absolute;left:510px;top:1000px;width:25px;height:20px"
        (self.root / "reference/index.html").write_text(page(body=f'<div style="{position};background:red"></div>'))
        self.write_product(page(body=f'<div style="{position};background:blue"></div>'))
        result = self.measure(self.exclude)
        self.assertEqual(result["status"], "FAIL", result)
        self.assertGreaterEqual(result["visual_evidence"]["bbox"]["x"], 510)
        self.assertGreaterEqual(result["visual_evidence"]["bbox"]["y"], 1000)

    def test_nested_excluded_controls_and_out_of_scope_baseline(self):
        (self.root / "reference/index.html").write_text(page(body='<span>Keep</span><aside><button>Shell only</button></aside>'))
        self.write_product(page(body='<span>Keep</span>'))
        result = self.measure([{"reference_selector":"aside", "target_selector":"aside"}])
        self.assertEqual(result["status"], "PASS", result)
        self.case["reference"] = "product/index.html"
        self.assertEqual(self.measure()["status"], "UNVERIFIED")
