import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gargli import design_browser, inputs, repair_observation as obs


def receipt(digest="1" * 64):
    return {"checker": "gargli-design", "status": "FAIL", "code": "DESIGN_MISMATCH",
            "case": "form", "id": "design:form",
            "visual_evidence": {"reference_sha256": "0" * 64, "current_sha256": digest}}


class ObservationCacheTests(unittest.TestCase):
    snapshot = "f" * 64

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dest = self.root / "history.db.repair-evidence"

    def record(self, row):
        side = {"controls": {"checkbox": 2}, "tables": []}
        return {"format": obs._FORMAT, "binding": obs._binding(row), "snapshot": self.snapshot,
                "geometry": {"reference": side, "current": copy.deepcopy(side)}}

    def test_cache_is_bounded_atomic_private_and_digest_bound(self):
        one, two = receipt(), receipt("2" * 64)
        for r in (one, two):
            self.assertIsNotNone(obs._publish(self.dest, self.record(r), r, self.snapshot))
            self.assertIsNotNone(obs.read_observation(self.dest, r, snapshot=self.snapshot))
        self.assertIsNone(obs.read_observation(self.dest, one, snapshot=self.snapshot))
        files = list(self.dest.iterdir())
        self.assertEqual(len(files), 1)
        self.assertIsNone(obs.read_observation(self.dest, two, snapshot="a"*64))
        self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.dest.stat().st_mode & 0o777, 0o700)
        r = self.record(two)
        r["geometry"]["current"]["tables"] = [{"free text": "do not return this"}]
        files[0].write_text(json.dumps(r))
        self.assertIsNone(obs.read_observation(self.dest, two, snapshot=self.snapshot))

    def test_reject_mismatched_id_public_directory_and_symlink(self):
        row = receipt()
        with self.assertRaises(ValueError):
            obs._binding({**row, "id": "design:other"})
        self.dest.mkdir(mode=0o755)
        with self.assertRaises(ValueError):
            obs._publish(self.dest, self.record(row), row, self.snapshot)
        self.dest.chmod(0o700)
        value = self.root / "original"
        value.write_text("preserve")
        (self.dest / obs._SLOT).symlink_to(value)
        self.assertIsNone(obs.read_observation(self.dest, row, snapshot=self.snapshot))
        with self.assertRaises(OSError):
            obs._publish(self.dest, self.record(row), row, self.snapshot)
        self.assertEqual(value.read_text(), "preserve")
        self.assertTrue((self.dest / obs._SLOT).is_symlink())

    def test_stale_staged_bytes_do_not_dispatch(self):
        (self.root / "a").write_text("first")
        (self.root / "b").write_text("second")
        cfg = {"baseline": ["a"], "target": ["b"]}
        frozen = {"criteria": {"baseline": inputs.inventory(self.root, ["a"])},
                  "design_cases": [{"id": "form"}]}
        with patch.object(obs.adapters, "_execute") as execute:
            self.assertIsNone(obs.replay(self.root, cfg, frozen, receipt(), snapshot="0"*64, destination=self.dest))
            execute.assert_not_called()
        self.assertFalse(self.dest.exists())


@unittest.skipUnless(importlib.util.find_spec("playwright"), "Requires browser extra")
class RepairReplayBrowserTests(unittest.TestCase):
    def test_official_captures_replay_measured_row_drift_and_reject_wrong_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            table = "<table><thead><tr><th><input type=checkbox></th></tr></thead><tbody>" + (
                "<tr><td><input type=checkbox></td><td>Private text</td></tr>" * 6) + "</tbody></table>"
            body = "<main>" + table + "</main>"
            for name, margin in (("ref", 3), ("product", 8)):
                (root/name).mkdir()
                (root/name/"index.html").write_text(
                    "<!DOCTYPE html><style>input{margin-top:%dpx}</style>" % margin + body)
            case = {"id": "form", "state": "initial", "region": "body", "reference": "ref/index.html",
                    "target": "product/index.html", "reference_selector": "main", "target_selector": "main",
                    "viewport": {"width": 360, "height": 320}, "max_changed_fraction": 0.01}
            from gargli.visual import PreviewBudget
            result = design_browser.compare(root, case, baseline=["ref"], target_roots=["product"],
                                             preview_budget=PreviewBudget())
            config = {"baseline": ["ref"], "target": ["product"]}
            row = {**result, "checker": "gargli-design", "id": "design:form", "case": "form"}
            frozen = {"design_cases": [case], "criteria": {"baseline": inputs.inventory(root, ["ref"])}}
            sha = inputs.inventory(root, ["product"])
            destination = root/"slot"
            self.assertEqual(row["status"], "FAIL")
            observed = obs.replay(root, config, frozen, row, snapshot=sha, destination=destination)
            self.assertIsNotNone(observed)
            self.assertEqual(obs.read_observation(destination, row, snapshot=sha), observed)
            self.assertNotIn("Private text", json.dumps(observed))
            for side, margin in (("reference", 3), ("current", 8)):
                geom = observed["geometry"][side]
                self.assertEqual(geom["controls"], {"checkbox": 7})
                self.assertEqual(geom["tables"][0]["rows"], 7)
                self.assertEqual(geom["tables"][0]["samples"][0]["widgets"][0]["margin_block_start"], margin)
            self.assertIn("native_detail", observed)
            wrong = copy.deepcopy(row)
            wrong["visual_evidence"]["current_sha256"] = "a" * 64
            self.assertIsNone(obs.replay(root, config, frozen, wrong, snapshot=sha, destination=destination))
            self.assertEqual(obs.read_observation(destination, row, snapshot=sha), observed)
