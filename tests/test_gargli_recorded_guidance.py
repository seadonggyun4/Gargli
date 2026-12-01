"""Replay frozen P6 React/Tailwind QA observations from 2026-12-01.

Values below come from the cases-json SQLite receipts for auto trials 2 and 3.
Database SHA-256, in order:
ff1d368b8d3b788f8baa031c63f5ded04b442df0343235a6122cfb0f5ef24dc0
cf99fec76ab1b881ff1883f6cf02e088f84c9a72360189eb45e4ad42abe70f24

The first column preserves all 15 statuses (+ PASS, - FAIL). The four metric
pairs preserve changedPct and meanChannelError; None means the screen was not
measured. Two representative pixel regions were measured from the archived
reference/current PNGs with the grader's frozen channel-difference rule (>16).
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from gargli import guidance, visual
from gargli.history import History
from gargli.progress import repair_policy
from gargli.service import view


ITEMS = (
    "visual-desktop-dashboard", "visual-desktop-sms", "visual-mobile-dashboard", "visual-mobile-sms",
    "category-data", "sms-management", "assignment-filter", "contact-form", "schedule-edit",
    "sending-history", "overdue-dialog", "reset-state", "react-rendering", "tailwind-utilities",
    "source-reimplementation",
)

ROUND_2 = (
    ("----+-------+++", ((7.887, 8.35), None, (14.103, 14.42), None)),
    ("----++++-++++++", ((7.908, 8.409), (7.457, 7.907), (14.121, 14.464), (16.507, 20.867))),
    ("----+++++++++++", ((4.776, 4.742), (7.381, 7.788), (12.652, 12.46), (16.318, 20.575))),
    ("----+++++++++++", ((1.897, 1.208), (4.701, 4.385), (3.356, 1.438), (6.777, 7.721))),
    ("----+++++++++++", ((1.401, 0.997), (3.599, 3.083), (1.401, 0.606), (6.63, 7.634))),
    ("----+++++++++++", ((1.401, 0.997), (3.579, 3.067), (1.401, 0.606), (6.606, 7.597))),
    ("--+-+++++++++++", ((1.28, 0.942), (3.689, 3.324), (0.928, 0.391), (5.852, 6.401))),
)

ROUND_3 = (
    ("------------+++", ((6.348, 5.985), None, (11.984, 12.538), None)),
    ("----+++++++++++", ((6.348, 5.985), (7.551, 8.331), (11.984, 12.538), (21.323, 32.274))),
    ("----+++++++++++", ((5.252, 4.55), (6.219, 6.522), (9.62, 8.673), (21.347, 31.111))),
    ("----+++++++++++", ((1.633, 1.185), (4.681, 4.842), (1.734, 0.654), (14.086, 22.964))),
    ("----+++++++++++", ((1.633, 1.185), (4.426, 4.455), (1.734, 0.654), (6.442, 7.315))),
    ("----+++++++++++", ((1.152, 0.888), (3.413, 3.168), (1.266, 0.572), (5.964, 6.543))),
    ("----+++++++++++", ((1.194, 0.894), (3.445, 3.171), (1.428, 0.596), (5.964, 6.543))),
    ("----+++++++++++", ((1.178, 0.892), (3.418, 3.166), (1.367, 0.587), (5.958, 6.527))),
)

# One fully measured hotspot per recorded case, retaining the full-image bounds and hashes.
LOCATIONS = {
    (2, 7, "visual-desktop-sms"): {
        "viewport": {"width": 1440, "height": 900},
        "reference_sha256": "ff22feeed2f93f861016d6cbb80b7edf5dda3e7e7d76715e6c813152537e2306",
        "current_sha256": "0bc91dd84a49ac33fa71b02240167a8fe6f6fce53bfa51f1a2521460e039f362",
        "diff_sha256": "8690fdd16ff2ed89a7a450bf6707ab51b68ab5f5ccb5c5fa1954be8f6611580b",
        "changed_pixels": 47815,
        "bbox": {"x": 0, "y": 24, "width": 1440, "height": 825},
        "patches": [{"x": 384, "y": 624, "width": 48, "height": 48, "changed_pixels": 823}],
        "threshold": {"metric": "changedPct", "maximum": 1, "observed": 3.689},
    },
    (3, 7, "visual-mobile-dashboard"): {
        "viewport": {"width": 390, "height": 844},
        "reference_sha256": "baf26c0838dce363ea7fb5ec459af84cb275262bdf6bf52af530024a10942ceb",
        "current_sha256": "4b45a1b3bf00f38a88fe8c2dffccc4a7880ef817c84958d8714082827c873fcd",
        "diff_sha256": "aedbad5b8a5614dc83481ed7d97b03b0c5d52f69f84dfba0bb0ad892649c3ca5",
        "changed_pixels": 4702,
        "bbox": {"x": 0, "y": 17, "width": 390, "height": 776},
        "patches": [{"x": 48, "y": 0, "width": 48, "height": 48, "changed_pixels": 852}],
        "threshold": {"metric": "changedPct", "maximum": 1, "observed": 1.428},
    },
}


class RecordedGuidanceTests(unittest.TestCase):
    def replay(self, number, attempts, version):
        with TemporaryDirectory() as state:
            history = History(Path(state) / "history.db")
            history.register("p6", "frozen", {"checklist": {"items": [{"id": k} for k in ITEMS]},
                                              "repair_policy": repair_policy(version=version)})
            records = []
            for attempt, (statuses, metrics) in enumerate(attempts, 1):
                self.assertEqual(len(statuses), len(ITEMS))
                rows = []
                for index, (item_id, mark) in enumerate(zip(ITEMS, statuses)):
                    status = {"+": "PASS", "-": "FAIL"}[mark]
                    row = {"id": item_id, "status": status, "code": "CASE_PASSED" if mark == "+" else "CASE_FAILED",
                           "checker": "browser"}
                    if index < len(metrics) and metrics[index] is not None:
                        row["progress_metrics"] = {
                            key: {"direction": "minimize", "min_delta": 0.1, "value": value}
                            for key, value in zip(("changedPct", "meanChannelError"), metrics[index])}
                    location = LOCATIONS.get((number, attempt, item_id))
                    if location and version == 2:
                        row["visual_evidence"] = visual.reported(location, visual.PreviewBudget(), with_previews=False)
                    rows.append(row)
                fresh, pending = history.begin("p6", "frozen", str(attempt), f"submission-{attempt}")
                self.assertTrue(fresh)
                failures = [(r["id"], "browser@p6-react-progress-1", r["code"]) for r in rows if r["status"] == "FAIL"]
                run = history.finish(pending["run_id"], {"items": rows, "verdict": "CHANGES_REQUIRED"},
                                     failures=failures)
                progress = run["result"]["progress"]
                compared = history.status(progress["compared_to_run_id"]) if progress["compared_to_run_id"] else None
                records.append((progress, guidance.describe(view(run, None), compared)))
            return records

    def test_round_two_mobile_dashboard_pass_preserves_its_own_checkpoint(self):
        old_progress, old_feedback = self.replay(2, ROUND_2, version=1)[-1]
        self.assertEqual((old_progress["passed"], old_progress["best_attempt"], old_feedback["reason"]),
                         (12, 5, "NO_PROGRESS"))
        progress, feedback = self.replay(2, ROUND_2, version=2)[-1]
        self.assertEqual((progress["state"], progress["best_attempt"], progress["coverage_candidate"]["attempt"]),
                         ("mixed", 5, 7))
        self.assertEqual((feedback["action"], feedback["targeted_continuation"], feedback["passes_observed"]),
                         ("revise", True, 12))
        self.assertIn("visual-mobile-dashboard", feedback["protect_items"])
        first = feedback["focus_items"][0]
        self.assertEqual((first["item"], first["metric_deltas"]["meanChannelError"]["change"]),
                         ("visual-desktop-sms", 0.241))
        self.assertEqual(first["location"]["patches"][0],
                         {"x": 384, "y": 624, "width": 48, "height": 48, "changed_pixels": 823})

    def test_round_three_localizes_a_regression_then_stops_on_exhausted_patience(self):
        old_progress, old_feedback = self.replay(3, ROUND_3, version=1)[-1]
        records = self.replay(3, ROUND_3, version=2)
        before = records[-2][1]
        focus = before["focus_items"][0]
        self.assertEqual((before["action"], focus["item"], focus["metric_deltas"]["changedPct"]["change"]),
                         ("revise", "visual-mobile-dashboard", 0.162))
        self.assertEqual(focus["location"]["patches"][0],
                         {"x": 48, "y": 0, "width": 48, "height": 48, "changed_pixels": 852})
        progress, final = records[-1]
        self.assertEqual(progress["best_attempt"], old_progress["best_attempt"])
        self.assertEqual((final["action"], final["reason"]), ("stop", old_feedback["reason"]))
        self.assertEqual((progress["passed"], progress["coverage_candidate"]["attempt"], final["reason"]),
                         (11, 6, "NO_PROGRESS"))
        self.assertFalse(progress["targeted_continuation"])
