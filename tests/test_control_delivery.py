"""A reviewed key, the original window, and the fresh deployed transactions must agree."""
import unittest

from gargli.control_delivery import verify, verify_prints


class ControlDeploymentEvidence(unittest.TestCase):
    def setUp(self):
        self.plan = {"control": "list", "source_documents": ["opener", "preview"],
                     "arrivals": {"landing": ["get-list"], "records": ["get-records"]}}
        self.rows = [
            {"receipt_sha256": receipt, "route": route, "resource_type": kind,
             "url_sha256": url, "request_sha256": request}
            for receipt, route, kind, url, request in (
                ("r0", "opener", "document", "u0", "get-opener"),
                ("r1", "preview", "document", "u1", "get-preview"),
                ("r2", "landing", "document", "u2", "get-list"),
                ("r3", "records", "fetch", "u3", "get-records"))
        ]
        self.action = {"kind": "navigation", "source_url_sha256": "u1", "landed_url_sha256": "u2-with-fragment",
                       "landed_document_url_sha256": "u2", "mode": "document"}
        self.payload = {"reviewed_controls": [{"id": "list", "activation": self.action}]}
        self.evidence = {"source_documents": ["r0", "r1"], "arrivals": ["r2", "r3"], "control": "list",
                         "source_url_sha256": "u1", "landed_url_sha256": "u2-with-fragment"}
        self.proof = {"reviewed_navigation": self.evidence, "target_url_sha256": "u2-with-fragment",
                      "document_url_sha256": "u1"}

    def check(self):
        return verify(self.plan, self.proof, self.payload, self.rows)

    def test_popup_and_navigated_document_have_separate_transactions(self):
        self.assertEqual(self.check()["source_documents"], ["r0", "r1"])
        self.rows[2]["url_sha256"] = "some-other-query"
        with self.assertRaises(ValueError):
            self.check()

    def test_original_window_receipt_cannot_be_used_as_arrival(self):
        self.evidence["arrivals"] = ["r0", "r3"]
        with self.assertRaises(ValueError):
            self.check()

    def test_print_receipt_must_belong_to_actual_preview(self):
        printed = {"reviewed_controls": [{"activation": {"kind": "print_job", "proof": {
            "document_url_sha256": "u1", "service_receipt_sha256": "r1"}}}]}
        verify_prints(printed, self.rows[1])
        for source in (self.rows[0], {**self.rows[1], "receipt_sha256": "stale"}):
            with self.subTest(source=source), self.assertRaises(ValueError):
                verify_prints(printed, source)
