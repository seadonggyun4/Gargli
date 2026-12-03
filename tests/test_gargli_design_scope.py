import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from gargli.design_scope import check_dispatch, compile_scope, excluded_item, guard_observations


PROMPT = "CMS에 들어갈 시스템이므로 로그인 페이지·상단 바·우측 메뉴는 구현하지 마, 나머지는 시안대로 구현해줘"


class DesignScopeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "source").mkdir()
        (self.root / "site").mkdir()
        (self.root / "source/ref.html").write_text("<html><main>본문</main></html>", encoding="utf8")
        self.config = {"design": {"request": "source/input.txt", "manifest": "source/views.json"},
                       "baseline": ["source"], "target": ["site"]}
        self.manifest = {
            "regions": [{"id": "body", "label": "신청 본문", "aliases": ["main content"]},
                        {"id": "login", "label": "로그인 페이지", "aliases": ["login page"]},
                        {"id": "topbar", "label": "상단 바", "aliases": [],
                         "reference_selector": "header.system", "target_selector": ".shell-top"},
                        {"id": "left-menu", "label": "좌측 메뉴", "aliases": ["left menu"]}],
            "cases": [{"id": "default-" + key, "region": key, "reference": "source/ref.html",
                       "target": "site/main.html", "reference_selector": element, "target_selector": element,
                       "viewport": {"width": 1280, "height": 720}}
                      for key, element in (("body", "main"), ("login", "body"), ("topbar", "header"), ("left-menu", "nav"))],
        }

    def compile(self, prompt=PROMPT):
        (self.root / "source/input.txt").write_text(prompt, encoding="utf8")
        (self.root / "source/views.json").write_text(json.dumps(self.manifest, ensure_ascii=False), encoding="utf8")
        return compile_scope(self.root, self.config)

    def test_same_reference_without_exclusions_covers_each_region(self):
        scope = self.compile("이 시안을 React와 Tailwind로 구현해줘.")
        self.assertEqual({c["region"] for c in scope["cases"]}, {"body", "login", "topbar", "left-menu"})
        self.assertFalse(scope["excluded"])
        self.assertTrue(all(not c["excluded_regions"] for c in scope["cases"]))
        self.assertEqual(scope["request_sha256"], hashlib.sha256((self.root / "source/input.txt").read_bytes()).hexdigest())

    def test_cms_prompt_keeps_body_and_left_menu_without_masking_body_as_login_page(self):
        scope = self.compile()
        ids = [item["id"] for item in scope["items"]]
        self.assertEqual(ids[:2], ["design:default-body", "design:default-left-menu"])
        self.assertEqual(len(ids), 3)
        self.assertTrue(ids[2].startswith("design:surface-"))
        self.assertEqual(scope["cases"][-1]["reference_selector"], "body")
        self.assertEqual(set(scope["excluded_cases"]), {"default-login", "default-topbar"})
        self.assertTrue(any("우측 메뉴" in n for n in scope["unmatched_exclusions"]))
        mask = [{"reference_selector": "header.system", "target_selector": ".shell-top"}]
        self.assertTrue(all(c["excluded_regions"] == mask for c in scope["cases"]))

    def test_english_aliases_and_whole_korean_regions(self):
        en = self.compile("Do not implement the login page, top bar and right menu. Implement the rest from the design.")
        ko = self.compile("CMS가 담당하는 로그인 페이지와 상단 바는 제외해줘. 나머지는 시안대로 구현해줘.")
        self.assertEqual(en["excluded_cases"], ko["excluded_cases"])
        self.assertEqual(en["manifest_sha256"], ko["manifest_sha256"])
        self.assertNotEqual(en["request_sha256"], ko["request_sha256"])

    def test_ownership_and_the_original_mockup_wording(self):
        for request in (
            "CMS에 들어갈 시스템이기 때문에 시안의 가안 로그인페이지, topbar, 우측 메뉴는 구현할 필요가 없어.",
            "CMS에서 로그인 페이지·상단 바·우측 메뉴를 담당합니다.",
            "로그인 페이지·상단 바·우측 메뉴는 이미 CMS에서 구성되어 있어요.",
            "The CMS provides the mock login page, top bar, and right menu.",
        ):
            with self.subTest(request=request):
                self.assertEqual(set(self.compile(request)["excluded_cases"]),
                                 {"default-login", "default-topbar"})

    def test_scope_decisions_are_exact_not_substring_or_negation_guesses(self):
        positive = self.compile("상단 바는 제외하지 마. Include the login page.")
        self.assertEqual(positive["excluded"], [])
        for request in ("로그인 페이지 버튼은 구현하지 마", "상단 바를 제외해도 될까?",
                        "상단 바를 제외하지 말라는 뜻이 아니다", "상단 바를 제외해줘. 상단 바를 구현해줘.",
                        "Do not implement features based on the top bar unless asked.",
                        "Consider whether we should exclude the top bar."):
            with self.subTest(request=request), self.assertRaisesRegex(ValueError, "DESIGN_SCOPE_REVIEW_REQUIRED"):
                self.compile(request)

    def test_role_specific_aliases_and_declared_absence(self):
        self.manifest["regions"].append({"id": "right-panel", "label": "우측 메뉴", "aliases": [], "present": False})
        scope = self.compile()
        no_right = next(e for e in scope["excluded"] if e["id"] == "right-panel")
        self.assertFalse(no_right["present"])
        self.assertTrue(any(m.get("target_selector", "").find("right-menu") >= 0
                            and "reference_selector" not in m for m in scope["cases"][0]["excluded_regions"]))
        self.assertEqual(scope["unmatched_exclusions"], [])
        self.assertIn("design:default-left-menu", [i["id"] for i in scope["items"]])

    def test_rejects_scope_with_no_independent_case_for_present_region_even_if_excluded(self):
        self.manifest["cases"] = [c for c in self.manifest["cases"] if c["region"] != "login"]
        with self.assertRaisesRegex(ValueError, "DESIGN_COVERAGE_REQUIRED.*login"):
            self.compile()

    def test_region_alias_collision_requires_review(self):
        self.manifest["regions"][0]["aliases"].append("TOP BAR")
        with self.assertRaisesRegex(ValueError, "ambiguous region alias"):
            self.compile()

    def test_disabled_or_repurposed_comparison_paths_rejected(self):
        for bad in ("site/ref.html", "source/../site/ref.html", "/source/ref.html"):
            self.manifest["cases"][0]["reference"] = bad
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "exclusively"):
                self.compile()
        self.manifest["cases"][0]["reference"] = "source/missing.html"
        with self.assertRaisesRegex(ValueError, "DESIGN_SOURCE_REQUIRED"):
            self.compile()
        (self.root / "source/missing.html").symlink_to("ref.html")
        with self.assertRaisesRegex(ValueError, "DESIGN_SOURCE_REQUIRED"):
            self.compile()

    def test_caller_cannot_resurrect_excluded_trusted_case(self):
        self.manifest["bindings"] = [{"checker": "ui", "case": "switch-login", "region": "login"}]
        scope = self.compile()
        agent = {"id": "LOGIN", "checker": "ui", "case": "switch-login", "expectation": "Opens"}
        self.assertIn("login", excluded_item(agent, scope))
        with self.assertRaisesRegex(ValueError, "conflicts"):
            excluded_item(dict(agent, design_region="body"), scope)
        self.assertIsNone(excluded_item(dict(agent, id="business", case="feature", design_region="body"), scope))

    def test_agent_label_alone_cannot_drop_business_case(self):
        scope = self.compile()
        business = {"checker": "calc", "case": "support", "id": "B02", "expectation": "보조금 한도 적용",
                    "design_region": "login"}
        with self.assertRaisesRegex(ValueError, "no evidence for excluded"):
            excluded_item(business, scope)
        shell = dict(business, expectation="로그인 페이지를 표시한다")
        self.assertIn("login", excluded_item(shell, scope))
        combined = dict(shell, expectation="로그인 페이지를 열고 좌측 메뉴를 통해 업무 화면으로 이동한다")
        with self.assertRaisesRegex(ValueError, "split the retained"):
            excluded_item(combined, scope)
        self.manifest["cases"][1]["target"] = "site/sign-in.html"
        native_check = dict(business, browser={"target": "site/sign-in.html"})
        self.assertIn("login", excluded_item(native_check, self.compile()))
        native_check["browser"]["target"] = "site/main.html"
        with self.assertRaisesRegex(ValueError, "no evidence"):
            excluded_item(native_check, scope)

    def test_mixed_unscoped_checks_cannot_silently_drop_content(self):
        scope = self.compile()
        agent = {"id": "shared", "checker": "ui", "case": "journey", "expectation": "본문 및 로그인 페이지를 구현한다"}
        with self.assertRaisesRegex(ValueError, "tag or split"):
            excluded_item(agent, scope)
        with self.assertRaisesRegex(ValueError, "unknown design_region"):
            excluded_item(dict(agent, design_region="content-typo"), scope)
        self.assertIsNone(excluded_item(dict(agent, expectation="로그인 페이지네이션을 확인한다"), scope))

    def test_shell_exclusions_prevent_legacy_fullscreen_repair_signals(self):
        filtered, entire = self.compile(), self.compile("시안대로 구현해줘")
        row = {"id": "native", "checker": "pw", "case": "dashboard", "design_region": "body", "expectation": "Runs"}
        for extra in ({"browser": {"reference": "source/all.png"}},
                      {"evidence_requirements": ["case_result", "screenshot"]},
                      {"id": "visual-desktop-dashboard"},
                      {"case": "dashboard", "expectation": "레이아웃 일치"}):
            with self.subTest(extra=extra):
                candidate = dict(row, **extra)
                with self.assertRaisesRegex(ValueError, "DESIGN_SCOPED_COMPARISON_REQUIRED"):
                    excluded_item(candidate, filtered)
                self.assertIsNone(excluded_item(candidate, entire))
        feature = dict(row, browser={"target": "site/index.html"}, expectation="Save accepts correct inputs.")
        self.assertIsNone(excluded_item(feature, filtered))

    def test_mixed_fixed_checker_requires_separate_commands_before_any_dispatch(self):
        scope = self.compile()
        body = {"id": "business", "checker": "suite", "case": "calculate"}
        shell = {"id": "sign-in", "checker": "suite", "case": "button"}
        specs = {"suite": {"argv": ["check", "--all"]}, "other": {"argv": ["check", "--all"]}}
        with self.assertRaisesRegex(ValueError, "DESIGN_CHECKER_SPLIT_REQUIRED"):
            check_dispatch([body, shell], [body], scope, specs)
        # A different checker name running the same command still executes the excluded suite.
        shell["checker"] = "other"
        with self.assertRaisesRegex(ValueError, "DESIGN_CHECKER_SPLIT_REQUIRED"):
            check_dispatch([body, shell], [body], scope, specs)
        # Every retained invocation of a mixed command must honor the allowlist.
        specs["suite"]["case_selection"] = "requested-v1"
        check_dispatch([body, shell], [body], scope, specs)
        extra = dict(body, id="second", checker="other", case="business-2")
        with self.assertRaisesRegex(ValueError, "DESIGN_CHECKER_SPLIT_REQUIRED"):
            check_dispatch([body, extra, shell], [body, extra], scope, specs)
        del specs["suite"]["case_selection"]
        check_dispatch([body, shell], [body], scope, {})
        specs["other"]["argv"] = ["check", "--login-only"]
        specs["suite"]["argv"] = ["check", "--body-only"]
        check_dispatch([body, shell], [body], scope, specs)

    def test_removed_caller_row_cannot_hide_known_excluded_case_in_same_suite(self):
        self.manifest["bindings"] = [{"checker": "suite", "case": "sign-in", "region": "login"}]
        scope = self.compile()
        body = {"id": "body", "checker": "suite", "case": "business"}
        with self.assertRaisesRegex(ValueError, "DESIGN_CHECKER_SPLIT_REQUIRED"):
            check_dispatch([body], [body], scope, {"suite": {"argv": ["check"]}})
        check_dispatch([body], [body], self.compile("시안을 구현해줘"), {"suite": {"argv": ["check"]}})

    def test_manual_manifest_cannot_downgrade_required_cases_to_runtime_optional(self):
        self.manifest["regions"][2]["presence"] = "runtime"
        with self.assertRaises(ValueError):
            self.compile()

    def test_excluded_region_cannot_use_page_wide_parent_as_its_mask(self):
        self.manifest["regions"][1].update(reference_selector="body", target_selector="body")
        with self.assertRaisesRegex(ValueError, "whole-document"):
            self.compile()

    def test_retained_tag_cannot_reinstate_an_excluded_ui_or_exclusive_page(self):
        self.manifest["cases"][1]["target"] = "site/sign-in.html"
        scope = self.compile()
        feature = {"id": "f", "checker": "feature", "case": "foo", "design_region": "body"}
        for extra in ({"expectation": "Restore the top bar"},
                      {"expectation": "우측 메뉴를 추가한다"},
                      {"expectation": "Opens", "browser": {"target": "site/sign-in.html"}}):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "DESIGN_SCOPE_REVIEW_REQUIRED"):
                excluded_item(dict(feature, **extra), scope)

    def test_legacy_checker_cannot_emit_fullscreen_images_or_shell_repair_guidance(self):
        aliases = self.compile()["excluded_aliases"]
        clean = {"status": "FAIL", "code": "CASE_FAILED", "observed": "The amount is wrong", "evidence": "receipt"}
        for conflicting in (
            {"observed": "Restore the top bar"},
            {"observed": "우측 메뉴를 추가하세요"},
            {"visual_evidence": {"previews": ["whole-page"]}},
            {"status":"PASS", "visual_evidence_issue": "INVALID_VISUAL_EVIDENCE"},
            {"progress_metrics": {"meanChannelError":2, "changedPct":5}},
        ):
            with self.subTest(conflicting=conflicting):
                cases = {"amount": clean, "other": dict(clean, **conflicting)}
                guard_observations(cases, aliases)
                self.assertEqual(cases["amount"], clean)
                self.assertEqual((cases["other"]["status"], cases["other"]["code"]), ("UNVERIFIED", "CHECKER_ERROR"))
                self.assertEqual(cases["other"]["evidence"], "receipt")
                self.assertNotIn("visual_evidence", cases["other"])
                self.assertNotEqual(cases["other"]["observed"], conflicting.get("observed"))

    def test_checker_bindings_cannot_be_ambiguous(self):
        binding = {"checker": "business", "case": "submit", "region": "body"}
        self.manifest["bindings"] = [binding, copy.deepcopy(binding)]
        with self.assertRaisesRegex(ValueError, "duplicate design checker binding"):
            self.compile()

    def test_content_surface_keeps_whole_pages_and_scopes_each_mask(self):
        self.manifest["regions"][3].update(reference_selector="aside", target_selector="#host > aside")
        prompt = "Exclude the login page, top bar and left menu."
        frame = {"reference_selector": ".layout > main", "target_selector": "#app .content",
                 "preserve_regions": ["left-menu"]}
        page = dict(self.manifest["cases"][0], reference_selector="body", target_selector="body")
        pages = [dict(page, id=f"desk-{i}", target=f"site/{i}.html") for i in range(12)]
        self.manifest["cases"] = pages + self.manifest["cases"][1:]
        # The omitted shell mappings share a route with their retained page.
        for case in self.manifest["cases"][12:]:
            case["target"] = pages[0]["target"]
        legacy = self.compile(prompt)
        for i, case in enumerate(pages):
            case["content_surface"] = dict(frame, reference_selector="body" if i == 11 else ".layout > main")
        scoped = self.compile(prompt)
        self.assertEqual(len(scoped["cases"]), 12)
        self.assertEqual(scoped["items"], legacy["items"])
        self.assertNotEqual(scoped["manifest_sha256"], legacy["manifest_sha256"])
        for old, new, declared in zip(legacy["cases"], scoped["cases"], pages):
            self.assertNotIn("content_surface", old)
            self.assertEqual(new["content_surface"], declared["content_surface"])
            self.assertEqual(new["excluded_regions"][0], old["excluded_regions"][0])
            self.assertEqual(new["excluded_regions"][1], dict(old["excluded_regions"][1], preserve_layout=True,
                                                              region_id="left-menu"))
            self.assertNotIn("preserve_layout", old["excluded_regions"][1])
        for case in pages:
            del case["content_surface"]
        self.assertEqual(self.compile(prompt), legacy)

    def test_component_surface_keeps_the_independent_generated_page(self):
        component = self.manifest["cases"][0]
        component.update(reference_selector="button", target_selector="button",
                         content_surface={"reference_selector": ".layout > main", "target_selector": "#app .content",
                                          "preserve_regions": ["topbar"]})
        scope = self.compile("Exclude the login page and top bar.")
        self.assertIn("content_surface", scope["cases"][0])
        initial = next(case for case in scope["cases"] if case["id"].startswith("surface-"))
        self.assertEqual([initial["reference_selector"], initial["target_selector"]], ["body", "body"])
        self.assertNotIn("content_surface", initial)

    def test_content_surface_rejects_unapproved_ids_ambiguous_roots_and_wide_masks(self):
        good = {"reference_selector": ".layout > main", "target_selector": '#app [role="main"]',
                "preserve_regions": ["topbar"]}
        invalid = [
            None, [], {}, dict(good, option=True), dict(good, preserve_regions=[]),
            dict(good, preserve_regions="topbar"), dict(good, preserve_regions=["topbar", "topbar"]),
            dict(good, preserve_regions=["unknown"]), dict(good, preserve_regions=["body"]),
            dict(good, preserve_regions=["login"]), dict(good, preserve_regions=[0]),
            dict(good, preserve_regions=[f"r{i}" for i in range(65)]),
            *[dict(good, reference_selector=s) for s in
              ("", "*", "body > *", "html", "main, #single", "css=main >> nth=0", ":has(main)", "a" * 241)],
        ]
        for value in invalid:
            with self.subTest(surface=value), self.assertRaises(ValueError):
                self.manifest["cases"][0]["content_surface"] = value
                self.compile()
        self.manifest["cases"][0]["content_surface"] = good
        self.assertIn("content_surface", self.compile()["cases"][0])
        for selector in ("body > *", "html > body", "header:nonsense()"):
            with self.subTest(mask=selector), self.assertRaisesRegex(ValueError, "content_surface"):
                self.manifest["regions"][2]["target_selector"] = selector
                self.compile()

    def test_content_surface_absence_is_side_specific_and_preserved_in_the_contract(self):
        self.manifest["regions"][3].update(reference_selector="aside", target_selector="#host > aside")
        prompt = "Exclude top bar, left menu and login page."
        surface = {"reference_selector":"body", "target_selector":"main",
                   "preserve_regions":["topbar", "left-menu"]}
        self.manifest["cases"][0]["content_surface"] = surface
        for absent in ({"reference":["topbar", "left-menu"]}, {"target":["topbar"]},
                       {"reference":["topbar"], "target":["left-menu"]}):
            with self.subTest(absent=absent):
                surface["absent_regions"] = absent
                case = self.compile(prompt)["cases"][0]
                self.assertEqual(case["content_surface"]["absent_regions"], absent)
                self.assertEqual([r["region_id"] for r in case["excluded_regions"]], ["topbar", "left-menu"])
        for absent in ({}, [], None, {"ref":["topbar"]}, {"reference":[]}, {"target":"topbar"},
                       {"reference":["topbar","topbar"]}, {"target":["body"]}, {"target":["unknown"]},
                       {"reference":["topbar"], "target":["left-menu","topbar"]}):
            with self.subTest(absent=absent), self.assertRaises(ValueError):
                surface["absent_regions"] = absent
                self.compile(prompt)
