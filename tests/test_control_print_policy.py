"""One frozen screen row verifies its preview pixels, accessible action and physical PDF independently."""
import base64
import copy
from hashlib import sha256
from tempfile import TemporaryDirectory
import unittest

from gargli import control_print, design_components, design_controls, design_states, inputs, png
import test_component_set_contract as components_fixture
import test_control_print as print_fixture
import test_reviewed_control_packets as widgets
import test_reviewed_control_scope as scope_fixture


def content(image):
    return base64.b64encode(image).decode("ascii")


class PrintPolicyScope(unittest.TestCase):
    def setUp(self):
        self.fixture = scope_fixture.ReviewedControlScopeTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.row = self.fixture.row
        for side in ("reference", "target"):
            self.row[side]["outcome"] = {"kind": "print_job", "identity_label": "Record ID",
                                         "expected_ids": ["SYN-A"]}
        self.fixture.fixture.manifest["cases"][0]["max_changed_fraction"] = 0.1

    def test_new_compile_freezes_zero_pdf_default_and_preserves_explicit_bound_and_group(self):
        case = self.fixture.compile()["cases"][0]
        self.assertEqual(case["control_contracts"][0]["pdf_max_changed_fraction"], 0)
        self.assertNotIn("pdf_max_changed_fraction", self.row)
        self.row["pdf_max_changed_fraction"] = 0.1
        scope = self.fixture.compile()
        revised = scope["cases"][0]
        self.assertEqual(revised["control_contracts"][0]["pdf_max_changed_fraction"], 0.1)
        self.assertEqual(revised["max_changed_fraction"], case["max_changed_fraction"])
        self.assertNotEqual(inputs.digest(case), inputs.digest(revised))
        self.assertEqual([row["id"] for row in scope["items"]], ["M4-FORM"])

    def test_five_previews_own_thirteen_print_controls_under_one_parent(self):
        manifest = self.fixture.fixture.manifest
        prototype = manifest["cases"][0]
        manifest["cases"], manifest["control_contracts"] = [], []
        states = []
        for index, count in enumerate((3, 3, 3, 2, 2)):
            child = f"preview-{index}"
            manifest["cases"].append(dict(prototype, id=child, state=f"Preview {index}"))
            states.append({"case": child, "kind": "screen"})
            for slot in range(1, count + 1):
                row = copy.deepcopy(self.row)
                row.update(id=f"print-{index}-{slot}", case=child)
                for side in ("reference", "target"):
                    row[side].update(position=slot, selector=f"#print-{slot}")
                if slot % 2 == 0:
                    row["pdf_max_changed_fraction"] = 0
                manifest["control_contracts"].append(row)
        manifest["requirements"] = [{"id": "M4-FORM", "states": states}]
        scope = self.fixture.compile()
        self.assertEqual([row["id"] for row in scope["items"]], ["M4-FORM"])
        self.assertEqual(scope["requirements"], manifest["requirements"])
        cases = scope["cases"]
        self.assertEqual([len(case["control_contracts"]) for case in cases], [3, 3, 3, 2, 2])
        self.assertEqual([case["max_changed_fraction"] for case in cases], [0.1] * 5)
        controls = [c for case in cases for c in case["control_contracts"]]
        self.assertEqual(len({c["id"] for c in controls}), 13)
        for case in cases:
            for c in case["control_contracts"]:
                self.assertEqual((c["parent"], c["case"], c["pdf_max_changed_fraction"]),
                                 ("M4-FORM", case["id"], 0))

    def test_threshold_must_be_bounded_paired_and_owned_by_the_single_control(self):
        for bad in (None, False, -0.001, 0.10001, "0", [], float("inf"), float("nan")):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                self.row["pdf_max_changed_fraction"] = bad
                self.fixture.compile()
        del self.row["pdf_max_changed_fraction"]
        self.row["target"]["outcome"]["pdf_max_changed_fraction"] = 0.1
        with self.assertRaises(ValueError):
            self.fixture.compile()
        self.row["target"]["outcome"] = {"selector": "#page", "before": "1", "after": "2"}
        self.row["pdf_max_changed_fraction"] = 0
        with self.assertRaises(ValueError):
            self.fixture.compile()
        self.row["reference"]["outcome"] = copy.deepcopy(self.row["target"]["outcome"])
        with self.assertRaises(ValueError):
            self.fixture.compile()


@unittest.skipUnless(all(design_states._pdf_tool(tool) for tool in ("pdfinfo", "pdftotext", "pdftoppm")),
                     "requires the Poppler raster, text and geometry tools")
class GroupedPrintPolicy(unittest.TestCase):
    width, height = 794, 1123

    def setUp(self):
        self.scope = PrintPolicyScope()
        self.scope.setUp()
        self.addCleanup(self.scope.doCleanups)

    @staticmethod
    def document(mark=False, record="SYN-A", size="595.5 842.25"):
        # Both A4 edges and this 0.75pt square are on exact device pixels at 96dpi.
        mark_command = b"0 g 30 30 0.75 0.75 re f\n" if mark else b""
        return print_fixture.pdf([record], size, graphics=mark_command)

    @staticmethod
    def envelope(request, case, side, control, changed, raw_pdf, document=None, bad=None):
        spec = control[side]
        ink = bytearray([0, 0, 0] * 100)
        ink[:3 * changed] = bytes([255, 0, 0]) * changed
        image = png._encoded([ink[i:i+30] for i in range(0, 300, 30)], 10, 10, 2)
        control_row = {"name": spec["name"], "identity": ["button", ""], "role": "button",
                       "states": dict(dict.fromkeys(design_controls._STATES), exposed=True),
                       "capabilities": {"tab_index": 0, "inert": False, "button_action": "button"}}
        box = [0, 0, 8, 4]
        frame = {"png": content(image), "box": {"x": 0, "y": 0, "width": 10, "height": 10},
                 "extent": {"scrollWidth": 10, "scrollHeight": 10}, "masked": False, "content": True,
                 "controls": [control_row], "boxes": [box], "effects": [], "styles": {}, "tables": None,
                 "position_space": "document", "origin": {"x": 0, "y": 0}}
        binding = design_states._binding(request, "M4-FORM", case["id"])
        proof = {"job_id": widgets.digest(side + "job")[:48],
                 "native_receipt_sha256": widgets.digest(side + "save"),
                 "preview_target_sha256": widgets.digest(side + "preview"),
                 "document_url_sha256": document["url_sha256"] if document else widgets.digest(side + "url"),
                 "service_receipt_sha256": document["receipt_sha256"] if document else None,
                 "binding_sha256": control_print._stamp(binding, side, control["id"], spec["outcome"]),
                 "pdf_sha256": sha256(raw_pdf).hexdigest(), "pdf": content(raw_pdf)}
        sample = widgets.ReviewedControlPackets.observation(spec["name"])
        sample.update(id=control["id"], bounds=box, activation={
            "kind": "print_job", "input": [{"key": "Enter", "at_control": True}], "proof": proof})
        if bad == "different-key":
            sample["activation"]["input"][0]["key"] = " "
        elif bad == "missing":
            del sample["activation"]["proof"]
        elif bad == "wrong-label":
            control_row["name"] = "Unexpected"
            sample.update(ax_name_sha256=widgets.digest("Unexpected"), activation=None)
        elif bad == "wrong-document":
            proof["service_receipt_sha256"] = widgets.digest("different-response")
        return {"binding": binding, "side": side,
                "input_sha256": request["snapshot"] if document else request["entries"][case[side]],
                "payload": {"frame": frame, "reviewed_controls": [sample]}}

    @staticmethod
    def deployed_inputs(case_id):
        fixture = components_fixture.ComponentContractTests()
        fixture.setUp()
        definition = fixture.definition
        definition["required_routes"] = {case_id: ["main", "style"]}
        responses = []
        for route in ("main", "style"):
            row = fixture.row(route)
            body = widgets.digest("")
            responses.append(dict(row, method="GET", request_body_sha256=body,
                                  request_sha256=inputs.digest(["GET", row["url_sha256"], body])))
        expected = design_components.expected(fixture.binding, definition["target_snapshot"])
        phase = {"members": {k: {"reason": "VERIFIED", "identity": v} for k, v in expected["members"].items()}}
        return fixture.binding, {"expected": expected, "before": phase, "after": phase}, responses

    def score(self, *, changed=10, mark=False, record="SYN-A", bad=None, deployed=False,
              pdf_fraction=None, legacy=False):
        compiled = self.scope.fixture.compile()["cases"][0]
        control, = compiled["control_contracts"]
        if pdf_fraction is not None:
            control["pdf_max_changed_fraction"] = pdf_fraction
        if legacy:
            control.pop("pdf_max_changed_fraction")
        case_id = compiled["id"]
        with TemporaryDirectory() as directory:
            deployment, audit, responses = self.deployed_inputs(case_id) if deployed else (None, None, [])
            request = {"requirements": [{"id": "M4-FORM", "states": [{"case": case_id, "kind": "screen"}]}],
                       "cases": [compiled], "entries": {compiled["reference"]: "b"*64, compiled["target"]: "a"*64},
                       "snapshot": deployment["component_set"]["target_snapshot"] if deployed else "c"*64,
                       "contract": "d"*64, "nonce": "e"*64, "baseline_sha256": "f"*64,
                       "evidence_root": directory}
            reference = self.envelope(request, compiled, "reference", control, 0, self.document())
            target = self.envelope(request, compiled, "target", control, changed, self.document(mark, record),
                                   responses[0] if deployed else None, bad)
            if deployed:
                target["deployment"] = {
                    "binding_sha256": inputs.digest(target["binding"]), "payload_sha256": inputs.digest(target["payload"]),
                    "capture_id": widgets.digest("capture"), "document_url_sha256": responses[0]["url_sha256"],
                    "target_url_sha256": responses[0]["url_sha256"], "responses": responses,
                }
            proof = design_states.record_state(request, "M4-FORM", case_id, reference=reference, current=target)
            batch = design_states.Batch(request, deployment)
            rows = batch.score({"cases": [{"id": "M4-FORM", "status": "OBSERVED", "states": [proof]}]},
                               ["M4-FORM"], service_audit=audit)
            self.assertEqual(list(rows), ["M4-FORM"])
            state, = rows["M4-FORM"]["state_results"]
            self.assertEqual(state["status"], rows["M4-FORM"]["status"])
            return state

    def test_on_screen_boundary_and_independent_single_pdf_pixel(self):
        identical = self.score(changed=0)
        self.assertEqual(identical["strict_pixels"], {"changed": 0, "compared": 100, "exact_match": True})
        self.assertEqual(identical["threshold"]["observed"], 0)
        for deployed in (False, True):
            with self.subTest(deployed=deployed):
                exact = self.score(deployed=deployed)
                self.assertEqual((exact["status"], exact["changed_pixels"]), ("PASS", 10), exact)
                self.assertEqual(exact["strict_pixels"], {"changed": 10, "compared": 100, "exact_match": False})
                self.assertEqual(exact["threshold"], {"metric": "changed_fraction", "observed": 0.1, "maximum": 0.1})
                if deployed:
                    self.assertEqual(exact["deployment_observation"]["members"], ["body", "shell"])
                paper = self.score(deployed=deployed, changed=9, mark=True)
                self.assertEqual((paper["status"], paper["changed_pixels"]), ("FAIL", 9), paper)
                self.assertEqual(paper["reviewed_controls"][0]["differences"]["target"], ["print_pixels_or_geometry"])
                screen = self.score(deployed=deployed, changed=12)
                self.assertEqual((screen["status"], screen["changed_pixels"]), ("FAIL", 12), screen)
                self.assertEqual(screen["strict_pixels"], {"changed": 12, "compared": 100, "exact_match": False})
                self.assertEqual(screen["threshold"]["observed"], 0.12)
                self.assertEqual(screen["reviewed_controls"][0]["status"], "PASS")

    def test_pdf_boundary_and_legacy_frozen_row(self):
        fraction = 1 / (self.width * self.height)
        self.assertEqual(self.score(mark=True, pdf_fraction=fraction)["status"], "PASS")
        self.assertEqual(self.score(mark=True, pdf_fraction=fraction / 2)["status"], "FAIL")
        self.assertEqual(self.score(mark=True, legacy=True)["status"], "PASS")
        self.assertEqual(self.score(mark=True)["status"], "FAIL")

    def test_generous_pixel_allowance_does_not_cover_identity_access_or_missing_attribution(self):
        for params, issue in (({"record": "SYN-B"}, "print_record_order"),
                              ({"bad": "different-key"}, "trusted_input"),
                              ({"bad": "wrong-label"}, "accessible_name")):
            with self.subTest(issue=issue):
                result = self.score(pdf_fraction=0.1, **params)
                self.assertEqual(result["status"], "FAIL", result)
                self.assertIn(issue, result["reviewed_controls"][0]["differences"]["target"])
        self.assertEqual(self.score(bad="missing", pdf_fraction=0.1)["status"], "UNVERIFIED")
        result = self.score(bad="wrong-document", deployed=True, pdf_fraction=0.1)
        self.assertEqual(result["code"], "STATE_PRINT_JOB_DOCUMENT_UNVERIFIED", result)
