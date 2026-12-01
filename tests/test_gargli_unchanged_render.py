"""A repeated full-resolution capture is useful only within the same measured state."""
from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from gargli import guidance
from gargli.mcp_tools import ToolSession


def submission(attempt):
    layout = {
        "source": "checker", "version": 1, "case_id": "small-view",
        "viewport": {"width": 390, "height": 844}, "state_sha256": "a" * 64,
        "basis_sha256": "b" * 64, "reference_sha256": "c" * 64, "current_sha256": "d" * 64,
        "matched": 0, "ambiguous": 0, "truncated": False, "nodes": [],
    }
    row = dict(id="list", case="small-view", checker="suite", status="FAIL", code="CASE_FAILED",
               layout_evidence=layout)
    return dict(lineage="trial", contract_digest="f" * 64, attempt=attempt, run_id=f"r{attempt}",
                input_digest=str(attempt) * 64, state="FINISHED", current_verdict="CHANGES_REQUIRED",
                remaining_revisions=4, next_action="revise",
                result=dict(verdict="CHANGES_REQUIRED", items=[row], progress={}))


class CaptureComparisonTests(unittest.TestCase):
    def test_actual_submit_reports_unchanged_scene_without_releasing_stop(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            fixture = submission(1)["result"]["items"][0]["layout_evidence"].copy()
            del fixture["source"]
            first = fixture["current_sha256"]
            visual = {k: fixture[k] for k in ("viewport", "reference_sha256", "current_sha256")}
            visual.update(diff_sha256="e" * 64, changed_pixels=1,
                          bbox=dict(x=0, y=0, width=1, height=1),
                          patches=[dict(x=0, y=0, width=1, height=1, changed_pixels=1)])
            # The last two source edits yield the same screenshot in this fixture.
            for name, value in (("layout", fixture), ("visual", visual)):
                (root / (name + ".json")).write_text(json.dumps(value))
            (root / "judge.py").write_text(
                "import json\nfrom pathlib import Path\n"
                "layout, visual = [json.loads(Path(x+'.json').read_text()) for x in ('layout','visual')]\n"
                "if Path('product').read_text() != 'initial':\n"
                "    layout['current_sha256'] = visual['current_sha256'] = 'f' * 64\n"
                "print(json.dumps({'cases':[{'id':'small-view','status':'FAIL','observed':'one changed pixel',"
                "'layout':layout,'visual':visual}]}))\n")
            config = root / "gargli.json"
            config.write_text(json.dumps({"task":"scene", "root":".", "environment":"fixture",
                "target":["product"], "baseline":["judge.py","layout.json","visual.json"],
                "checkers":{"suite":{"target_mode":"local-process","format":"cases-json","version":"1",
                    "layout_diagnostics":True,"argv":[sys.executable,"-B","judge.py"]}}}))
            product = root / "product"
            product.write_text("initial")
            tools = ToolSession(config)
            item = dict(id="list", case="small-view", checker="suite", basis="spec", expectation="match",
                        evidence_requirements=["case_result"])
            tools.call("gargli_register", {"checklist":dict(request="Build view", include=["screen"],
                       exclude=[], items=[item])})
            runs = []
            for request in ("initial", "edit-1", "edit-2"):
                product.write_text(request)
                snapshot = tools.call("gargli_status", {})
                runs.append(tools.call("gargli_submit", dict(request_id=request,
                    contract=snapshot["contract"], snapshot=snapshot["snapshot"])))
            self.assertEqual(runs[0]["result"]["items"][0]["layout_evidence"]["current_sha256"], first)
            self.assertNotIn("unchanged_renders", runs[1]["repair_guidance"])
            final = runs[-1]
            self.assertEqual((final["next_action"], final["stop_reason"]), ("stop", "NO_PROGRESS"))
            self.assertEqual(final["repair_guidance"]["compared_to"]["run_id"], runs[0]["run_id"])
            repeated = final["repair_guidance"]["unchanged_renders"]
            self.assertEqual((repeated["items"], repeated["previous_submission"]["run_id"]),
                             (["list"], runs[1]["run_id"]))

    def test_reports_previous_capture_even_when_retained_best_differs(self):
        best, previous, current = [submission(i) for i in (1, 2, 3)]
        best["result"]["items"][0]["layout_evidence"]["current_sha256"] = "7" * 64
        advice = guidance.describe(current, best, previous=previous)
        self.assertEqual(advice["compared_to"]["run_id"], "r1")
        self.assertEqual(advice["unchanged_renders"]["items"], ["list"])
        self.assertIn("next_inspection", advice["unchanged_renders"])
        self.assertEqual(advice["unchanged_renders"]["previous_submission"]["run_id"], "r2")
        current.update(next_action="stop", stop_reason="NO_PROGRESS")
        stopped = guidance.describe(current, best, previous=previous)
        self.assertEqual(stopped["action"], "stop")
        self.assertEqual(stopped["unchanged_renders"]["items"], ["list"])
        self.assertNotIn("next_inspection", stopped["unchanged_renders"])

    def test_distinct_or_unobserved_state_has_no_unchanged_image_claim(self):
        old, current = submission(1), submission(2)
        changes = [
            ((), "lineage", "other"), ((), "contract_digest", "other"), ((), "attempt", 0),
            ((), "state", "OUTCOME_UNKNOWN"), ((), "input_digest", current["input_digest"]),
            (("result",), "issue", "CHECKER_REVIEW_REQUIRED"),
            (("result", "items", 0), "checker", "second"), (("result", "items", 0), "case", "other"),
            (("result", "items", 0), "status", "UNVERIFIED"),
        ]
        for k in ("version", "case_id", "viewport", "state_sha256", "basis_sha256", "reference_sha256",
                  "current_sha256", "source"):
            changes.append((("result", "items", 0, "layout_evidence"), k, None))
        for path, field, value in changes:
            with self.subTest(path=path, field=field):
                changed = deepcopy(old)
                target = changed
                for part in path:
                    target = target[part]
                target[field] = value
                self.assertFalse(guidance._unchanged_renders(current, changed, current["result"]["items"]))
        current.update(current_verdict="STALE", next_action="stop", stop_reason="NO_PROGRESS")
        self.assertNotIn("unchanged_renders", guidance.describe(current, old, previous=old))
