"""Replay the reviewed-control evidence through the independent packet scorer."""
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import unittest

from gargli import design_reviewed_controls


def digest(value):
    return sha256(value.encode("utf-8")).hexdigest()


@dataclass
class Frame:
    controls: list
    control_boxes: list


class ReviewedControlPackets(unittest.TestCase):
    def setUp(self):
        self.contract = {"id": "page-next", "reference": self.button("▶ Next"),
                         "target": self.button("Next")}
        self.case = {"control_contracts": [self.contract], "geometry_tolerance_px": 0}
        self.left = self.observation("▶ Next")
        self.right = self.observation("Next")
        self.ref = self.frame("▶ Next")
        self.target = self.frame("Next")

    @staticmethod
    def button(name):
        return {"position": 1, "kind": "activate", "role": "button", "name": name, "key": "Enter",
                "visible_text": "▶ Next", "outcome": {"selector": "#page", "before": "1", "after": "2"}}

    @staticmethod
    def frame(name):
        row = {"role": "button", "name": name, "states": {"exposed": True, "disabled": None},
               "capabilities": {"button_action": "button", "inert": False}}
        return Frame([row], [[0, 0, 50, 20]])

    @staticmethod
    def observation(name):
        return {"id": "page-next", "position": 1, "text_sha256": digest("▶ Next"), "widget": True,
                "static": False, "tab_index": 0, "disabled": False, "plain_action": True,
                "bounds": [0, 0, 50, 20], "focus_reached": True, "focus_changes": [], "exposed": True,
                "ax_role": "button", "ax_name_sha256": digest(name),
                "activation": {"before": digest("1"), "after": digest("2"),
                               "keys": [{"key": "Enter", "at_control": True}]}}

    def score(self, rows):
        return design_reviewed_controls.compare(self.case, self.ref, self.target, [self.left], rows)

    def test_incomplete_duplicate_foreign_and_substituted_node_evidence_is_unverifiable(self):
        for rows in ([], [self.right] * 2, [{**self.right, "id": "prev"}],
                     [{**self.right, "position": 2}], [{**self.right, "activation": None}],
                     [{**self.right, "ax_name_sha256": self.left["ax_name_sha256"]}],
                     [{**self.right, "bounds": [0, 0, 51, 20]}],
                     [{k: v for k, v in self.right.items() if k != "focus_changes"}]):
            with self.subTest(fields=list(rows[0]) if rows else []), self.assertRaises(ValueError):
                self.score(rows)

    def test_authentic_wrong_result_or_wrong_focus_is_a_failure(self):
        for field, value, reason in (("before", digest("3"), "initial_outcome"),
                                     ("after", digest("3"), "action_outcome"),
                                     ("keys", [{"key": "Enter", "at_control": False}], "trusted_key")):
            observation = deepcopy(self.right)
            observation["activation"][field] = value
            projected, [receipt] = self.score([observation])
            self.assertEqual(receipt["differences"]["target"], [reason])
            self.assertEqual(receipt["status"], "FAIL")
            self.assertIs(projected, self.target)

    def test_changed_click_area_blocks_even_with_unchanged_labels_and_correct_action(self):
        self.target.control_boxes[0][2] += 1
        self.right["bounds"][2] += 1
        _, [result] = self.score([self.right])
        self.assertEqual(result["differences"], {"target": ["bounds"]})

    def test_original_native_observation_and_undeclared_sibling_are_preserved(self):
        sibling = self.frame("Keep").controls[0]
        self.target.controls.append(sibling)
        self.target.control_boxes.append([55, 0, 50, 20])
        projected, [receipt] = self.score([self.right])
        self.assertEqual(receipt["status"], "PASS")
        self.assertEqual(self.target.controls[0]["name"], "Next")
        self.assertEqual(projected.controls[0]["name"], "▶ Next")
        self.assertIs(projected.controls[1], sibling)


if __name__ == "__main__":
    unittest.main()
