import importlib.util
from pathlib import Path
import tempfile
import unittest

from gargli.design_surfaces import ensure_surfaces


class ReviewedSurfacesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "prototype").mkdir()
        (self.root / "prototype/index.html").write_text("<main><button>Go</button><p>Content</p></main>")
        self.regions = {"business":{}, "shell":{}}
        self.base = {"id":"one", "region":"business", "reference":"prototype/index.html",
                     "target":"product/index.html", "viewport":{"width":1200,"height":800},
                     "reference_selector":"button", "target_selector":".cta", "max_changed_fraction":0.01}

    def cover(self, *cases, excluded=(), baseline=("prototype",)):
        return ensure_surfaces(self.root, list(cases), self.regions, list(baseline), excluded_ids=excluded)

    def test_button_does_not_cover_contents_and_ids_are_stable(self):
        more = dict(self.base, id="another", reference_selector="p", target_selector="p",
                    max_changed_fraction=0.005)
        checks = self.cover(self.base, more)
        self.assertEqual(len(checks), 3)
        self.assertEqual(checks[-1]["reference_selector"], "body")
        self.assertEqual(checks[-1]["max_changed_fraction"], 0.005)
        self.assertEqual(self.cover(more, self.base)[-1], checks[-1])
        self.assertNotIn("actions", checks[-1])
        self.assertEqual(self.base["reference_selector"], "button")

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "install the optional design browser dependencies")
    def test_running_whole_document_finds_broken_retained_sidebar_beyond_matching_main(self):
        from gargli.design_browser import browser_session, compare
        source = ('<style>body{margin:0}aside{color:red}header{height:70px}</style>'
                  '<header>CMS header</header><aside>Retained links</aside><main>Business</main>')
        (self.root / "prototype/index.html").write_text(source)
        (self.root / "product").mkdir()
        (self.root / "product/index.html").write_text(
            source.replace("color:red", "color:blue").replace("<header>CMS header</header>", ""))
        rows = self.cover(dict(self.base, reference_selector="main", target_selector="main", max_changed_fraction=0))
        self.assertEqual([c["reference_selector"] for c in rows], ["main", "body"])
        with browser_session() as browser:
            results = [compare(self.root, case, browser=browser, baseline=["prototype"], target_roots=["product"],
                               excluded_regions=[{"reference_selector":"header","target_selector":"header"}])
                       for case in rows]
        self.assertEqual([r["status"] for r in results], ["PASS", "FAIL"], results)

    def test_viewport_and_target_path_both_scope_the_contract(self):
        full = dict(self.base, reference_selector="body", target_selector="body")
        mobile = dict(self.base, id="mobile", viewport={"width": 390, "height": 844})
        other_route = dict(self.base, id="second-build", target="other/index.html")
        checks = self.cover(full, mobile, other_route)
        self.assertEqual({(c["target"],c["viewport"]["width"]) for c in checks[3:]},
                         {("other/index.html",1200), ("product/index.html",390)})
        self.assertEqual({c["viewport"]["width"] for c in self.cover(mobile)[1:]}, {390,1280})
        mobile_full = dict(mobile, reference_selector="body", target_selector="body")
        self.assertEqual(self.cover(mobile_full), [mobile_full])

    def test_per_action_coverage_and_explicit_dialog_surface(self):
        actions = [{"kind":"click","reference_selector":"#show","target_selector":"#open"}]
        dialog = dict(self.base, id="dialog", actions=actions,
                      reference_selector="dialog", target_selector="[role='dialog']")
        initial = dict(self.base, reference_selector="body", target_selector="body")
        self.assertEqual(len(self.cover(initial, dialog)), 2)
        button = dict(dialog, reference_selector="dialog button", target_selector="dialog button")
        checks = self.cover(button)
        self.assertEqual(len(checks), 3)
        self.assertNotIn("actions", checks[1])
        self.assertEqual(checks[-1]["actions"], actions)

    def test_custom_root_is_an_independent_reviewed_contract(self):
        paper = dict(self.base, reference_selector=".sheet", target_selector="article.review")
        self.assertEqual(len(self.cover(paper)), 2)
        self.regions["business"] = {"surface_root":{"reference_selector":".sheet", "target_selector":"article.review"}}
        self.assertEqual([row["reference_selector"] for row in self.cover(paper)], [".sheet", "body"])
        action = [{"kind":"click", "reference_selector":".open", "target_selector":".open"}]
        opened = dict(paper, id="sheet-open", actions=action)
        self.assertEqual([r["reference_selector"] for r in self.cover(paper, opened)], [".sheet", ".sheet", "body"])
        sub = dict(paper, reference_selector=".sheet button", target_selector="article.review button")
        self.assertEqual(self.cover(sub)[-1]["reference_selector"], "body")
        self.regions["business"]["surface_root"] = {"reference_selector":"button","target_selector":".cta"}
        self.assertEqual(self.cover(self.base)[-1]["reference_selector"], "body")

    def test_missing_route_rejected_but_checker_fixtures_do_not_expand_scope(self):
        (self.root / "checks").mkdir()
        (self.root / "checks/unrelated.html").write_text("Test fixture")
        (self.root / "prototype/node_modules/library").mkdir(parents=True)
        (self.root / "prototype/node_modules/library/help.html").write_text("Dependency")
        self.cover(self.base, baseline=["prototype","checks"])
        (self.root / "prototype/sub").mkdir()
        (self.root / "prototype/sub/edit.html").write_text("Edit")
        with self.assertRaisesRegex(ValueError, "DESIGN_COVERAGE_REQUIRED:.*prototype/sub/edit.html"):
            self.cover(self.base, baseline=["prototype","checks"])
        # A narrowly authorized reference file does not grant directory discovery.
        self.cover(self.base, baseline=["prototype/index.html","checks"])

    def test_excluded_page_is_not_resurrected_and_excluded_component_cannot_waive_content(self):
        scope = dict(self.base, region="shell", reference_selector="body", target_selector="body")
        self.assertEqual(self.cover(scope, excluded=["shell"]), [scope])
        with self.assertRaisesRegex(ValueError, "map the retained content"):
            self.cover(self.base | {"region":"shell"}, excluded=["shell"])
        mobile = dict(self.base, id="mobile", viewport={"width":390, "height":844}, region="shell")
        default = dict(self.base, reference_selector="body", target_selector="body")
        result = self.cover(default, mobile, excluded=["shell"])
        self.assertEqual(result[-1]["region"], "business")
        self.assertEqual(result[-1]["viewport"], mobile["viewport"])

    def test_missing_explicit_page_can_only_be_omitted_after_its_route_is_mapped(self):
        (self.root / "prototype/login.html").write_text("CMS")
        with self.assertRaisesRegex(ValueError, "login.html"):
            self.cover(self.base, excluded=["shell"])
        login = dict(self.base, id="login", reference="prototype/login.html", target="product/login.html",
                     region="shell", reference_selector="body", target_selector="body")
        cases = self.cover(self.base, login, excluded=["shell"])
        self.assertEqual(len([c for c in cases if c["region"] == "shell"]), 1)
        self.assertEqual(cases[-1]["target"], "product/index.html")
