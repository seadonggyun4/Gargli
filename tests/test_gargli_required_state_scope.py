"""Pin one official requirement to all of its reviewed, individually named states."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from gargli.design_scope import compile_scope


class RequiredStateScopeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "reference").mkdir()
        (self.root / "product").mkdir()
        (self.root / "reference/form.html").write_text(
            "<html><body><main><button>Open</button>"
            "<dialog><button>Save</button></dialog></main></body></html>", encoding="utf8")
        (self.root / "reference/request.txt").write_text("Build the form.", encoding="utf8")
        self.config = {"baseline": ["reference"], "target": ["product"],
                       "design": {"request": "reference/request.txt", "manifest": "reference/views.json",
                                  "state_checker": "trusted-states"}}
        base = {"region": "workspace", "reference": "reference/form.html", "target": "product/form.html",
                "reference_selector": "body", "target_selector": "body",
                "viewport": {"width": 1280, "height": 800}, "max_changed_fraction": 0}
        self.manifest = {
            "regions": [{"id": "workspace", "label": "Business form", "aliases": []}],
            "cases": [dict(base, id="closed-case", state="closed"),
                      dict(base, id="open-case", state="open", reference_selector="dialog",
                           target_selector="dialog", actions=[{"kind": "click", "reference_selector": "button",
                                                            "target_selector": "button"}])],
            "requirements": [{"id": "M4-FORM", "states": [
                {"case": "closed-case", "kind": "screen"}, {"case": "open-case", "kind": "keyboard"}]}],
        }

    def compile(self, manifest=None, config=None):
        candidate = self.manifest if manifest is None else manifest
        (self.root / "reference/views.json").write_text(json.dumps(candidate), encoding="utf8")
        return compile_scope(self.root, self.config if config is None else config)

    def test_group_counts_once_and_preserves_state_actions_kinds_and_tolerance(self):
        scope = self.compile()
        self.assertEqual([case["state"] for case in scope["cases"]], ["closed", "open"])
        self.assertEqual([case["max_changed_fraction"] for case in scope["cases"]], [0, 0])
        self.assertEqual(scope["cases"][1]["actions"], self.manifest["cases"][1]["actions"])
        self.assertEqual(scope["requirements"], self.manifest["requirements"])
        self.assertEqual([(row["id"], row["checker"], row["case"]) for row in scope["items"]],
                         [("M4-FORM", "trusted-states", "M4-FORM")])
        self.manifest["requirements"][0]["states"][1]["kind"] = "a4"
        revised = self.compile()
        self.assertNotEqual(scope["manifest_sha256"], revised["manifest_sha256"])
        self.assertEqual([r["id"] for r in scope["items"]], [r["id"] for r in revised["items"]])

    def test_keyboard_actions_are_bounded_ordered_and_pinned_to_keyboard_only(self):
        original = self.compile()
        keyboard = self.manifest["requirements"][0]["states"][1]
        keyboard["keys"] = ["Tab", "Tab", "Shift+Tab", "Enter"]
        reviewed = self.compile()
        self.assertEqual(reviewed["requirements"][0]["states"][1]["keys"], keyboard["keys"])
        self.assertNotEqual(original["manifest_sha256"], reviewed["manifest_sha256"])
        for invalid in ([], "Tab", [None], [{}], ["Meta+Q"], ["Tab"] * 33):
            with self.subTest(keys=invalid), self.assertRaisesRegex(ValueError, "navigation keys"):
                keyboard["keys"] = invalid
                self.compile()
        for kind in ("a4", "screen"):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "navigation keys"):
                keyboard.update(kind=kind, keys=["Space"])
                self.compile()

    def test_101_states_keep_14_visual_parents_and_150_business_items(self):
        from gargli import inputs

        prototype = self.manifest["cases"][0]
        self.manifest.update(cases=[], requirements=[])
        for i in range(14):
            states = []
            for number in range(8 if i < 3 else 7):
                key = f"screen-{i}-state-{number}"
                self.manifest["cases"].append(dict(prototype, id=key, state=f"state-{number}"))
                states.append({"case": key, "kind": ("screen", "keyboard", "a4")[number % 3]})
            self.manifest["requirements"].append({"id": f"M4-{i}", "states": states})
        scope = self.compile()
        business = [{"id":f"feature-{i}", "checker":"business", "case":f"feature-{i}",
                     "basis":"feature brief", "expectation":"correct result",
                     "evidence_requirements":["case_result"]} for i in range(150)]
        combined = inputs.checklist({"request":"Implement the form", "include":["web"], "exclude":[],
                                     "items": business + scope["items"]})
        self.assertEqual(len(scope["cases"]), 101)
        self.assertEqual(len(combined["items"]), 164)
        business[0]["id"] = "M4-0"
        with self.assertRaisesRegex(ValueError, "duplicate item ID"):
            inputs.checklist({**combined, "items": business + scope["items"]})

    def test_count_binding_requires_native_proof_and_stays_mandatory(self):
        self.manifest["cases"][1]["toggle_count"] = {
            "buttons": ".filters button", "value": "#count", "rows": "tbody tr",
            "key": "data-id", "basis": "Filtered row count",
        }
        with self.assertRaisesRegex(ValueError, "toggle_count requires a separate native design case"):
            self.compile()
        self.manifest["requirements"][0]["states"].pop()
        scope = self.compile()
        self.assertEqual([(r["id"], r["checker"]) for r in scope["items"]],
                         [("M4-FORM", "trusted-states"), ("design:open-case", "gargli-design")])
        self.assertEqual(scope["cases"][1]["toggle_count"], self.manifest["cases"][1]["toggle_count"])

    def test_multiple_groups_and_nonmembers_get_their_own_row(self):
        form = self.manifest["cases"][0]
        self.manifest["cases"].extend([dict(form, id="summary", state="ready"),
                                       dict(form, id="independent", state="other")])
        self.manifest["requirements"].append({"id": "M4-SUMMARY", "states": [{"case": "summary", "kind": "a4"}]})
        scope = self.compile()
        self.assertEqual([(r["id"], r["checker"]) for r in scope["items"]],
                         [("M4-FORM", "trusted-states"), ("M4-SUMMARY", "trusted-states"),
                          ("design:independent", "gargli-design")])

    def test_automatic_full_page_fallback_stays_independent_and_cannot_be_swallowed(self):
        self.manifest["cases"][0].update(reference_selector="main", target_selector="main")
        # The initial retained component and the open dialog still need an independent whole-page scene.
        scope = self.compile()
        fallback, = [c for c in scope["cases"] if c["id"].startswith("surface-")]
        self.assertIn(("design:" + fallback["id"], "gargli-design"),
                      [(r["id"], r["checker"]) for r in scope["items"]])
        self.manifest["requirements"][0]["states"].append({"case": fallback["id"], "kind": "screen"})
        with self.assertRaisesRegex(ValueError, "explicitly declared, retained"):
            self.compile()

    def test_unknown_or_overlapping_children_duplicate_states_and_names_do_not_register(self):
        scenarios = [
            ("unknown", lambda m: m["requirements"][0]["states"][0].update(case="missing")),
            ("repeated member", lambda m: m["requirements"][0]["states"].append({"case": "closed-case", "kind": "a4"})),
            ("overlap", lambda m: m["requirements"].append({"id": "second", "states": [{"case": "open-case", "kind": "screen"}]})),
            ("parent collision", lambda m: m["requirements"].append(copy.deepcopy(m["requirements"][0]))),
            ("child collision", lambda m: m["requirements"][0].update(id="open-case")),
            ("child ID", lambda m: m["cases"][1].update(id="closed-case")),
            ("duplicate state label", lambda m: m["cases"][1].update(state="closed ")),
            ("implicit state label", lambda m: m["cases"][0].pop("state")),
            ("unknown kind", lambda m: m["requirements"][0]["states"][0].update(kind="intended")),
            ("empty groups", lambda m: m.update(requirements=[])),
            ("empty states", lambda m: m["requirements"][0].update(states=[])),
            ("extra state key", lambda m: m["requirements"][0]["states"][0].update(status="PASS")),
            ("extra group key", lambda m: m["requirements"][0].update(optional=True)),
            ("oversized group", lambda m: m["requirements"][0].update(states=m["requirements"][0]["states"] * 129)),
        ]
        for name, change in scenarios:
            with self.subTest(name=name), self.assertRaises(ValueError):
                manifest = copy.deepcopy(self.manifest)
                change(manifest)
                self.compile(manifest)

    def test_one_region_per_group_and_omitted_region_never_counts_as_observed(self):
        self.manifest["regions"].append({"id": "host", "label": "top bar", "aliases": [],
                                        "reference_selector": "header", "target_selector": "header"})
        self.manifest["cases"].append(dict(self.manifest["cases"][0], id="host-case", region="host", state="initial"))
        self.manifest["requirements"][0]["states"].append({"case":"host-case", "kind":"screen"})
        with self.assertRaisesRegex(ValueError, "one retained region"):
            self.compile()
        (self.root / "reference/request.txt").write_text("Omit top bar.", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "explicitly declared, retained"):
            self.compile()
        del self.manifest["requirements"][0]["states"][-1]
        scope = self.compile()
        self.assertEqual(scope["excluded_cases"], ["host-case"])
        self.assertEqual([r["id"] for r in scope["items"]], ["M4-FORM"])

    def test_both_manifest_and_local_checker_must_opt_in(self):
        without_groups = {key: value for key, value in self.manifest.items() if key != "requirements"}
        config = copy.deepcopy(self.config)
        del config["design"]["state_checker"]
        with self.assertRaisesRegex(ValueError, "selected together"):
            self.compile(config=config)
        with self.assertRaisesRegex(ValueError, "selected together"):
            self.compile(without_groups)
        for field in ({"external_checker":"production"}, {"state_checker":"gargli-design"}):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "distinct local checker"):
                mixed = copy.deepcopy(self.config)
                mixed["design"].update(field)
                self.compile(config=mixed)
        scope = self.compile(without_groups, config)
        self.assertNotIn("requirements", scope)
        self.assertEqual([r["id"] for r in scope["items"]], ["design:closed-case","design:open-case"])


if __name__ == "__main__":
    unittest.main()
