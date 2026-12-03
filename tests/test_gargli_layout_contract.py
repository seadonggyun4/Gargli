"""A configured checker's optional DOM evidence can explain a failure without changing its grade."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

from gargli import layout
from gargli.adapters import run_checker, validate_checker
from gargli.mcp_tools import ToolSession


VIEW = {"width": 320, "height": 200}


def side(box, **styles):
    return {"box": box, "visibility": layout._visibility(box, VIEW),
            "display": "block", "direction": "none", "align": "other", "justify": "other",
            "numeric": "normal", "shrink": None, "declared_width": None, "lines": None, **styles}


def node(index, parent, tag, ref, cur):
    return {"id": f"n{index}", "parent": None if parent is None else f"n{parent}", "direct": parent is not None,
            "tag": tag, "match": "structure", "reference": ref, "current": cur}


def sample():
    frame = side([0, 0, 320, 200], display="grid", align="center")
    return {"version": 1, "case_id": "view", "viewport": VIEW, "state_sha256": "a" * 64, "basis_sha256": "b" * 64,
            "reference_sha256": "c" * 64, "current_sha256": "d" * 64, "matched": 28, "ambiguous": 2,
            "truncated": True, "nodes": [
                node(0, None, "main", frame, frame),
                node(1, 0, "section", side([0, -50, 300, 300]), side([0, -32, 300, 264])),
                node(2, 1, "table", side([0, 30, 300, 60]), side([0, 48, 300, 60])),
                node(3, 1, "div", side([0, 201, 300, 60], display="flex", direction="row"),
                     side([0, 219, 300, 24], display="flex", direction="row")),
                node(4, 3, "svg", side([0, 201, 14, 14], declared_width=14, shrink=0),
                     side([0, 219, 7, 14], declared_width=14, shrink=1)),
                node(5, 3, "span", side([14, 201, 120, 58], lines=4), side([7, 219, 127, 22], lines=2)),
                node(6, 2, "td", side([20, 30, 80, 15], numeric="tabular"), side([20, 48, 80, 15]))]}


def pixels():
    rect = {"x": 1, "y": 1, "width": 1, "height": 1}
    return {"viewport": VIEW, "reference_sha256": "c" * 64, "current_sha256": "d" * 64, "diff_sha256": "e" * 64,
            "changed_pixels": 1, "bbox": rect, "patches": [{**rect, "changed_pixels": 1}]}


class LayoutEvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.checker = self.root / "judge.py"
        self.checker.write_text("from pathlib import Path\nprint(Path('cases.json').read_text())\n")
        self.spec = {"format": "cases-json", "argv": [sys.executable, "-B", str(self.checker)],
                     "layout_diagnostics": True}
        self.row = {"id": "view", "status": "FAIL", "observed": "Measured", "visual": pixels(), "layout": sample()}

    def call(self, rows, **kwargs):
        (self.root / "cases.json").write_text(json.dumps({"cases": rows}))
        return run_checker(self.spec, ["view"], self.root, **kwargs)["cases"]["view"]

    def test_measurements_and_compatible_explanations_are_separate(self):
        checked = self.call([self.row])
        self.assertEqual((checked["status"], checked["code"]), ("FAIL", "CASE_FAILED"))
        report = checked["layout_evidence"]
        self.assertEqual(report["source"], "checker")
        guide = layout.describe(report)
        kinds = {entry["kind"]: entry for entry in guide["hypotheses"]}
        self.assertEqual(set(kinds), {"flex_width_constraint", "text_wrapping", "centered_container_shift",
                                      "numeric_glyph_spacing"})
        self.assertEqual(kinds["flex_width_constraint"]["nodes"], ["n4", "n3", "n5"])
        self.assertEqual(kinds["centered_container_shift"]["nodes"], ["n1", "n2", "n5", "n0"])
        obs = {o["id"]: o for o in guide["observations"]}
        self.assertEqual((obs["n5"]["reference"]["lines"], obs["n5"]["current"]["lines"]), (4, 2))
        self.assertEqual(obs["n5"]["current"]["visibility"], "outside")
        self.assertTrue(guide["truncated"])
        self.assertEqual(guide["ambiguous"], 2)

    def test_sparse_or_incomparable_graph_never_establishes_a_cause(self):
        record = sample()
        nodes = record["nodes"]
        # A centered-looking sample at just one state, a text range on only one
        # side, and a flex-like ancestor instead of a direct parent are insufficient.
        for n in nodes:
            for which in ("reference", "current"):
                n[which]["lines"] = None
                n[which]["numeric"] = "normal"
        nodes[1]["current"]["box"][1] += 9
        nodes[4]["direct"] = False
        validated = layout.reported(record, "view", pixels())
        self.assertEqual(layout.describe(validated)["hypotheses"], [])
        self.assertEqual(layout.describe(dict(validated,nodes=[]))["hypotheses"], [])

    def test_only_related_descendants_establish_a_center_displacement(self):
        record = sample()
        # Both captures have the same nonzero offset from the center-aligned
        # parent's midpoint. The visible table moves by half the height loss.
        for side_name in ("reference", "current"):
            record["nodes"][1][side_name]["box"][1] -= 15
        def kinds():
            review = layout.describe(layout.reported(record, "view", pixels()))
            return {h["kind"] for h in review["hypotheses"]}
        self.assertIn("centered_container_shift", kinds())
        # A nearby table with the same motion in a different container gives
        # no evidence that the first container's height displaced that table.
        record["nodes"][2]["parent"] = "n0"
        self.assertNotIn("centered_container_shift", kinds())
        record["nodes"][2]["parent"] = "n1"
        record["nodes"][0]["current"]["align"] = "start"
        self.assertNotIn("centered_container_shift", kinds())

    def test_operator_supplied_multilingual_case_must_match_exactly(self):
        title = "결제: 모바일"
        record = dict(sample(), case_id=title)
        self.assertEqual(layout.reported(record, title, pixels())["case_id"], title)
        for other in ("다른 제목", "a\u202eb", "x" * 129, " a", "a\n"):
            with self.subTest(title=other), self.assertRaises(ValueError):
                layout.reported(dict(record, case_id=other), title if other=="다른 제목" else other, pixels())

    def test_untrusted_values_and_bad_graph_drop_only_optional_evidence(self):
        for field, value in (("version", True), ("viewport", dict(VIEW, height=201)), ("matched", False),
                             ("ambiguous", 1201), ("ambiguous", 1200), ("truncated", 1), ("truncated", False),
                             ("current_sha256", "b" * 64),
                             ("case_id", "another"), ("state_sha256", "elsewhere"),
                             ("private_label", "discard-me"), ("nodes", sample()["nodes"] * 3)):
            with self.subTest(field=field):
                output = self.call([{**self.row, "layout": dict(sample(), **{field:value})}])
                self.assertEqual((output["status"],output["layout_evidence_issue"]), ("FAIL","INVALID_LAYOUT_EVIDENCE"))
                self.assertNotIn("layout_evidence", output)
                self.assertNotIn("discard-me", json.dumps(output))
        edits = [("parent", "n4"), ("id", "source-location"), ("tag", "discard-me"),
                 ("current.shrink", True), ("current.lines", -1), ("current.visibility", "inside"),
                 ("current.display", "discard-me"), ("current.box", [0, 219, 0, 0]),
                 ("current.box", [1.0e9, 219, 5, 7]), ("current.selector", "discard-me")]
        for field, value in edits:
            r = sample()
            target = r["nodes"][4]
            if "." in field:
                section, key = field.split(".")
                target = target[section]
            else:
                key = field
            target[key] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                layout.reported(r,"view",pixels())

    def test_capture_and_operator_opt_in_are_required_and_budgets_do_not_score(self):
        no_geometry = {k:v for k,v in self.row.items() if k != "layout"}
        self.assertEqual(self.call([no_geometry])["layout_evidence_issue"], "LAYOUT_NOT_REPORTED")
        behavior = {k:v for k,v in no_geometry.items() if k != "visual"}
        self.assertNotIn("layout_evidence_issue", self.call([behavior]))
        missing = {k:v for k,v in self.row.items() if k != "visual"}
        self.assertEqual(self.call([missing])["layout_evidence_issue"], "INVALID_LAYOUT_EVIDENCE")
        conflicting = dict(self.row, visual=dict(pixels(), reference_sha256="f"*64))
        self.assertEqual(self.call([conflicting])["layout_evidence_issue"], "INVALID_LAYOUT_EVIDENCE")
        for row in (dict(self.row, status="PASS"), dict(self.row, status="SKIP")):
            self.assertNotIn("layout_evidence", self.call([row]))
        duplicate = self.call([self.row,self.row])
        self.assertEqual(duplicate["code"], "AMBIGUOUS_CASE")
        self.assertNotIn("layout_evidence", duplicate)
        exhausted = self.call([self.row], layout_budget=layout.Budget(0))
        self.assertEqual((exhausted["status"],exhausted["layout_evidence_issue"]), ("FAIL","LAYOUT_BUDGET"))
        for bad in ("yes",1,None):
            with self.assertRaises(ValueError):
                validate_checker(dict(self.spec,layout_diagnostics=bad))
        del self.spec["layout_diagnostics"]
        self.assertNotIn("layout_evidence", self.call([self.row]))

    def test_mcp_carries_one_report_for_a_shared_checker_case(self):
        (self.root/"cases.json").write_text(json.dumps({"cases":[self.row]}))
        (self.root/"product").write_text("initial")
        cfg = self.root/"gargli.json"
        self.spec.update(version="1",target_mode="local-process")
        cfg.write_text(json.dumps({"task":"alias","root":".","target":["product"], "baseline":["judge.py","cases.json"],
                                   "environment":"local","checkers":{"ui":self.spec}}))
        check = {"include":["two recorded layout observations"], "exclude":[], "request":"Check two related requirements", "items":[
            {"id":k, "checker":"ui", "case":"view", "expectation":"matches design", "basis":"baseline",
             "evidence_requirements":["case_result"]} for k in ("one","two")]}
        session = ToolSession(cfg)
        session.call("gargli_register",{"checklist":check})
        snap=session.call("gargli_status",{})
        reply=session.call("gargli_submit",{"contract":snap["contract"],"snapshot":snap["snapshot"],"request_id":"first"})
        first,second=reply["result"]["items"]
        self.assertEqual(reply["current_verdict"],"CHANGES_REQUIRED")
        self.assertIn("layout_evidence",first)
        self.assertNotIn("layout_evidence",second)
        self.assertEqual(second["layout_evidence_item_id"],"one")
        primary,alias=reply["repair_guidance"]["focus_items"]
        self.assertTrue(primary["layout"]["hypotheses"])
        self.assertEqual(alias["layout_evidence_item_id"],"one")
        self.assertNotIn("layout",alias)
