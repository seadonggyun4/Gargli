"""Only frozen operator declarations may select exact controls for independent semantic checks."""
import copy
import hashlib
import unittest

import test_gargli_required_state_scope as samples
from gargli import inputs


class ReviewedControlScopeTests(unittest.TestCase):
    def setUp(self):
        self.fixture = samples.RequiredStateScopeTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.source = self.fixture.root / "reference/form.html"
        self.button = {
            "selector": "#next", "position": 1, "role": "button", "kind": "activate",
            "name": "▶ Next", "visible_text": "▶ Next", "key": "Enter",
            "outcome": {"selector": "#page", "before": "1 of 2", "after": "2 of 2"},
        }
        self.row = {
            "id": "advance-page", "parent": "M4-FORM", "case": "closed-case",
            "reference_sha256": hashlib.sha256(self.source.read_bytes()).hexdigest(),
            "reference": copy.deepcopy(self.button),
            "target": {**copy.deepcopy(self.button), "name": "Next page"},
        }
        self.fixture.manifest["control_contracts"] = [self.row]

    def compile(self):
        return self.fixture.compile()

    def test_contract_freezes_both_expectations_without_altering_visual_criteria_or_item_count(self):
        scope = self.compile()
        case, unrelated = scope["cases"]
        self.assertEqual(case["control_contracts"], [self.row])
        self.assertNotIn("control_contracts", unrelated)
        self.assertEqual(case["max_changed_fraction"], 0)
        self.assertEqual([r["id"] for r in scope["items"]], ["M4-FORM"])
        self.assertEqual(scope["requirements"], self.fixture.manifest["requirements"])
        self.row["target"]["name"] = "Next"
        self.assertNotEqual(self.compile()["manifest_sha256"], scope["manifest_sha256"])

    def test_reference_static_text_and_product_button_kept_distinct(self):
        self.row["reference"] = {"selector": "#note", "position": 2, "role": "static",
                                 "name": "", "visible_text": "Record", "kind": "static"}
        self.row["target"].update(visible_text="Record", name="Record details", key="Space")
        row, = self.compile()["cases"][0]["control_contracts"]
        self.assertNotIn("key", row["reference"])
        self.assertEqual(row["target"]["key"], "Space")

    def test_noninteractive_button_pair_has_no_activation(self):
        for side in ("reference", "target"):
            self.row[side]["kind"] = "disabled"
            del self.row[side]["key"], self.row[side]["outcome"]
        pair, = self.compile()["cases"][0]["control_contracts"]
        self.assertEqual(pair["target"]["kind"], "disabled")

    def test_duplicate_ids_positions_and_selectors_rejected(self):
        original = self.row
        for side, field in (("target", "position"), ("reference", "position"),
                            ("reference", "selector"), ("target", "selector"), (None, "id")):
            duplicate = copy.deepcopy(original)
            duplicate["id"] = "other"
            for binding in ("reference", "target"):
                duplicate[binding].update(position=2, selector="#other")
            if side is None:
                duplicate["id"] = original["id"]
            else:
                duplicate[side][field] = original[side][field]
            self.fixture.manifest["control_contracts"] = [original, duplicate]
            with self.subTest(side=side, field=field), self.assertRaises(ValueError):
                self.compile()

    def test_key_outcome_role_and_position_cannot_be_omitted_or_liberalized(self):
        invalid = [("target", "key", None), ("target", "outcome", None),
                   ("reference", "key", "Tab"), ("reference", "name", ""),
                   ("target", "role", "link"), ("reference", "position", True),
                   ("target", "position", 0), ("reference", "selector", "  "),
                   ("target", "outcome", {"selector": "#page", "before": None}),
                   ("target", "outcome", {"selector": "#page", "before": "1", "after": "1"})]
        for side, field, value in invalid:
            row = copy.deepcopy(self.row)
            if value is None:
                del row[side][field]
            else:
                row[side][field] = value
            self.fixture.manifest["control_contracts"] = [row]
            with self.subTest(side=side, field=field, value=value), self.assertRaises(ValueError):
                self.compile()

    def test_no_silent_active_to_disabled_or_static_target(self):
        original = self.row
        for before, after in (("activate", "disabled"), ("disabled", "activate"),
                              ("static", "disabled"), ("activate", "static")):
            row = copy.deepcopy(original)
            for side, kind in (("reference", before), ("target", after)):
                row[side]["kind"] = kind
                if kind != "activate":
                    del row[side]["key"], row[side]["outcome"]
                if kind == "static":
                    row[side].update(role="static", name="")
            self.fixture.manifest["control_contracts"] = [row]
            with self.subTest(before=before, after=after), self.assertRaises(ValueError):
                self.compile()

    def test_changed_reference_or_reassigned_owner_rejected_before_capture(self):
        for field, value in (("case", "open-case"), ("case", "absent"), ("parent", "other")):
            self.fixture.manifest["control_contracts"] = [{**self.row, field: value}]
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.compile()
        self.fixture.manifest["control_contracts"] = [self.row]
        self.source.write_text(self.source.read_text() + "<!-- new version -->")
        with self.assertRaisesRegex(ValueError, "reference SHA-256"):
            self.compile()

    def test_only_declared_manifest_supports_the_control_contract(self):
        manifest = self.fixture.manifest
        contract = manifest.pop("control_contracts")
        manifest["cases"][0]["control_contracts"] = contract
        with self.assertRaises(ValueError):
            self.compile()
        del manifest["cases"][0]["control_contracts"]
        manifest["requirements"][0]["states"][0]["control_contracts"] = contract
        with self.assertRaises(ValueError):
            self.compile()
        del manifest["requirements"]
        manifest["control_contracts"] = contract
        del self.fixture.config["design"]["state_checker"]
        with self.assertRaisesRegex(ValueError, "grouped state checker"):
            self.compile()

    def test_rejects_ninth_control_without_dropping_an_existing_one(self):
        controls = []
        for number in range(1, 10):
            row = copy.deepcopy(self.row)
            row["id"] = f"option-{number}"
            for side in ("reference", "target"):
                row[side].update(position=number, selector=f"#button-{number}")
            controls.append(row)
        self.fixture.manifest["control_contracts"] = controls[:8]
        self.assertEqual(len(self.compile()["cases"][0]["control_contracts"]), 8)
        self.fixture.manifest["control_contracts"] = controls
        with self.assertRaisesRegex(ValueError, "at most eight"):
            self.compile()

    def test_agent_checklist_cannot_supply_or_override_frozen_controls(self):
        item = {"id": "business", "checker": "test", "case": "case", "basis": "Specification",
                "expectation": "Records open correctly", "evidence_requirements": ["case_result"]}
        checklist = {"request": "Build the form", "include": ["form"], "exclude": [], "items": [item]}
        inputs.checklist(checklist)
        for destination in (checklist, item):
            destination["control_contracts"] = [self.row]
            with self.assertRaises(ValueError):
                inputs.checklist(checklist)
            del destination["control_contracts"]
