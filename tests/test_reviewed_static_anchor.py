"""Keep each passive source label and its next real button distinct at the same ordinal."""
from copy import deepcopy
from unittest import TestCase

from gargli import design_reviewed_controls as controls
import test_reviewed_control_packets as packets
import test_reviewed_control_scope as scope_fixture
import test_reviewed_static_sequences as passive


def declarations():
    docs = [passive.declarative("income", 6, 6), passive.declarative("tax", 6, 7)]
    button = packets.ReviewedControlPackets.button("Revalidate")
    button.update(selector="#refresh", visible_text="Revalidate", position=6)
    return docs + [{"id":"refresh", "reference":button, "target":{**button, "position":8},
                    "after_static":["income", "tax"]}]


class ReviewedStaticAnchor(TestCase):
    def setUp(self):
        self.scope = scope_fixture.ReviewedControlScopeTests()
        self.scope.setUp()
        self.addCleanup(self.scope.doCleanups)
        self.rows = declarations()
        for row in self.rows:
            row.update(parent=self.scope.row["parent"], case=self.scope.row["case"],
                       reference_sha256=self.scope.row["reference_sha256"])
        self.manifest = self.scope.fixture.manifest
        self.manifest["control_contracts"] = self.rows

    def test_explicit_slot_registers_in_each_screen_without_changing_tolerance_or_denominator(self):
        basis = self.manifest["cases"][0]
        labels = ("pending","education-added","can-complete","completed")
        cases = []
        controls_for_cases = []
        for label in labels:
            cases.append(dict(basis, id=label, state=label))
            ids = [row["id"]+"-"+label for row in self.rows]
            for key, row in zip(ids,self.rows):
                item = {**deepcopy(row), "case":label, "id":key}
                if "after_static" in item:
                    item["after_static"]=ids[:-1]
                controls_for_cases.append(item)
        self.manifest["cases"] = cases
        self.manifest["requirements"] = [{"id":self.scope.row["parent"],
                                           "states":[{"case":s,"kind":"screen"} for s in labels]}]
        self.manifest["control_contracts"] = controls_for_cases
        actual = self.scope.compile()
        self.assertEqual(len(actual["items"]), 1)
        self.assertEqual([case["id"] for case in actual["cases"]], list(labels))
        for case in actual["cases"]:
            self.assertEqual(case["max_changed_fraction"], basis["max_changed_fraction"])
            self.assertEqual([r["reference"]["position"] for r in case["control_contracts"]], [6,6,6])
            self.assertEqual([r["target"]["position"] for r in case["control_contracts"]], [6,7,8])

    def test_registration_rejects_implicit_partial_or_wrongly_ordered_prefix(self):
        changes = [
            lambda rows: rows[2].pop("after_static"),
            lambda rows: rows[2].update(after_static=["income"]),
            lambda rows: rows[2].update(after_static=["tax","income"]),
            lambda rows: rows[2].update(after_static=["income","income","tax"]),
            lambda rows: rows[2]["reference"].update(position=7),
            lambda rows: rows[2]["target"].update(position=9),
            lambda rows: rows[2]["target"].update(position=7),
            lambda rows: rows[0].update(after_static=[]),
            lambda rows: rows.reverse(),
            lambda rows: rows[2]["reference"].update(selector="#income"),
        ]
        for index, edit in enumerate(changes):
            rows = deepcopy(self.rows)
            edit(rows)
            self.manifest["control_contracts"] = rows
            with self.subTest(index=index), self.assertRaises(ValueError):
                self.scope.compile()


class ReviewedAnchorEvidence(TestCase):
    def setUp(self):
        self.rows = declarations()
        self.case = {"control_contracts":self.rows, "geometry_tolerance_px":0}
        self.ref, self.product = (packets.Frame([], []) for _ in range(2))
        for frame in (self.ref, self.product):
            for pos in range(5):
                frame.controls.extend(packets.ReviewedControlPackets.frame("Other"+str(pos)).controls)
                frame.control_boxes.append([pos*10,0,9,20])
        sequence = [[row["id"],6] for row in self.rows]
        self.left, self.right = [], []
        for slot, row in enumerate(self.rows):
            for side, frame, samples in (("reference", self.ref, self.left), ("target",self.product,self.right)):
                spec = row[side]
                observed = packets.ReviewedControlPackets.observation(spec["name"])
                bounds = [50+slot*10,0,9,20]
                observed.update(id=row["id"],bounds=bounds,position=spec["position"],
                                text_sha256=packets.digest(spec["visible_text"]))
                if side == "reference":
                    observed["static_sequence"] = deepcopy(sequence)
                if spec["kind"] == "static":
                    observed.update(widget=False, static=True, tab_index=-1, plain_action=False,
                                    focus_reached=False, ax_role="generic", activation=None)
                else:
                    event = spec["outcome"]
                    observed["activation"].update(before=packets.digest(event["before"]),
                                                  after=packets.digest(event["after"]))
                    frame.controls.extend(packets.ReviewedControlPackets.frame(spec["name"]).controls)
                    frame.control_boxes.append(bounds)
                samples.append(observed)
        for frame in (self.ref, self.product):
            frame.controls.extend(packets.ReviewedControlPackets.frame("Untouched").controls)
            frame.control_boxes.append([80,0,9,20])

    def score(self):
        return controls.compare(self.case, self.ref, self.product, self.left, self.right)

    def test_exact_pairs_keep_all_other_widgets_and_detect_unreviewed_sibling(self):
        projected, results = self.score()
        self.assertEqual([row["status"] for row in results], ["PASS"]*3)
        self.assertEqual((projected.controls,projected.control_boxes),
                         (self.ref.controls,self.ref.control_boxes))
        self.product.controls[-1]["name"] = "Wrong"
        projected, _ = self.score()
        self.assertNotEqual(projected.controls, self.ref.controls)

    def test_reversed_dom_order_or_button_before_label_fails_even_at_same_coordinates(self):
        for order in (["tax","income","refresh"], ["income","refresh","tax"]):
            for row in self.left:
                row["static_sequence"] = [[key,6] for key in order]
            self.left[-1]["activation"] = None
            projected, results = self.score()
            self.assertIs(projected, self.product)
            self.assertTrue(all("static_order" in r["differences"]["reference"] for r in results))

    def test_refresh_role_name_focus_and_action_stay_strict(self):
        spec = self.rows[-1]["reference"]
        sample = self.left[-1]
        for field, val, reason in (("role","link","role"),("name","Unapproved","accessible_name")):
            stored = self.ref.controls[5][field]
            self.ref.controls[5][field] = val
            observed = dict(sample,ax_role=self.ref.controls[5]["role"],
                            ax_name_sha256=packets.digest(self.ref.controls[5]["name"]),activation=None)
            self.assertIn(reason, controls._evidence(spec,observed,self.ref.controls,self.rows))
            self.ref.controls[5][field] = stored
        self.right[-1]["activation"]["after"] = packets.digest("Wrong")
        _, results = self.score()
        self.assertEqual(results[-1]["differences"],{"target":["action_outcome"]})
        self.left[-1].pop("static_sequence")
        with self.assertRaises(ValueError):
            self.score()
