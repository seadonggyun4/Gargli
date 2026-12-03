"""Browser-supplied toggle evidence may account only for the observed ordered surplus."""
import unittest

from gargli import design_controls
from gargli.design_browser import validate_options


def control(role, name):
    return {"role": role, "name": name, "identity": [name, ""],
            "states": {"exposed": True, "pressed": "true" if role == "button" else None},
            "capabilities": {"tab_index": 0}}


class OrderedToggleProofTests(unittest.TestCase):
    def setUp(self):
        self.left = [control("link", "Home"), control("textbox", "Name")]
        self.right = [self.left[0], control("button", "Review"), control("button", "All"), self.left[1]]

    def compare(self, pairs):
        return design_controls.compare(self.left, self.right, [[0, 0, 10, 10]] * len(self.left),
                                       [[0, 0, 10, 10]] * len(self.right), verified_promotions=pairs,
                                       actions=(), reference_effects=(), current_effects=())

    def test_proofs_cannot_remove_ordinary_or_out_of_order_controls(self):
        self.assertTrue(self.compare(((1, 1), (1, 2)))["match"])
        for invalid in ((), ((1, 2),), ((1, 2), (1, 1)), ((1, 1), (2, 2)),
                        ((1, 1), (1, 1)), ((0, 0), (1, 2)), ((1, 1), (3, 4))):
            with self.subTest(invalid=invalid):
                self.assertFalse(self.compare(invalid)["match"])

    def test_proved_insertions_preserve_strict_remaining_controls(self):
        self.right[-1] = control("checkbox", "Name")
        receipt = self.compare(((1, 1), (1, 2)))
        self.assertFalse(receipt["match"])
        self.assertTrue(receipt["first_differing_position"]["role_changed"])
        self.assertEqual(receipt["current_count"], 4)
        self.assertEqual(receipt["verified_toggle_buttons"]["positions"], [2, 3])

    def test_count_selector_contract_is_closed_and_bounded(self):
        binding = dict(buttons=".choices span", value="b", rows="tr", key="td", basis="Design section 4")
        validate_options({"toggle_count": binding})
        for invalid in (None, 1, {}, {**binding, "basis": ""}, {**binding, "rows": ".x" * 257},
                        {**binding, "predicate": "always"}, {**binding, "key": "a\0b"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_options({"toggle_count": invalid})
