"""Verify the measured business response belongs to the same deployed transaction."""
import base64
from copy import deepcopy
from hashlib import sha256
import unittest

from gargli import control_delivery


def digest(raw):
    return sha256(raw).hexdigest()


class WorkflowResponseTests(unittest.TestCase):
    def setUp(self):
        self.rows = []
        self.events = []
        for index, (method, data) in enumerate((("PUT", b'{"rating":5}'), ("GET", b'{"rating":5}'))):
            url = "https://service.invalid/review/sample"
            receipt = digest(str(index).encode())
            post = digest(b'{"rating":5}' if method == "PUT" else b"")
            self.rows.append({"receipt_sha256": receipt, "method": method, "url_sha256": digest(url.encode()),
                              "status": 200, "request_body_sha256": post, "resource_type": "fetch",
                              "body_sha256": digest(data)})
            self.events.append({"kind": "response", "event_id": digest(f"event-{index}".encode()),
                                "receipt_sha256": receipt, "method": method, "url": url, "status": 200,
                                "request_body_sha256": post, "body": base64.b64encode(data).decode()})

    def payload(self, events):
        return {"reviewed_controls":[{"id":"amount", "activation":{"kind":"workflow","events":events}}]}

    def test_verified_write_then_fresh_read(self):
        control_delivery.verify_workflow_responses(self.payload(self.events), self.rows)

    def test_other_body_actor_method_status_or_duplicate_cannot_substitute(self):
        for key, value in (
                ("receipt_sha256", "0"*64), ("body", "e30="), ("method", "POST"),
                ("url", "https://service.invalid/review/other"), ("status", 403),
                ("request_body_sha256", "f"*64)):
            events = deepcopy(self.events)
            events[0][key] = value
            with self.subTest(key=key), self.assertRaises((KeyError, ValueError)):
                control_delivery.verify_workflow_responses(self.payload(events), self.rows)
        for events in (self.events[::-1], self.events[:1]*2):
            with self.subTest(negative=events[0]["method"]), self.assertRaises(ValueError):
                control_delivery.verify_workflow_responses(self.payload(events), self.rows)
        p = self.payload(self.events)
        p["reviewed_controls"].append({"id":"separate-control", "activation":{"kind":"workflow","events":self.events}})
        with self.assertRaises(ValueError):
            control_delivery.verify_workflow_responses(p, self.rows)

    def test_no_workflow_leaves_existing_control_report_intact(self):
        control_delivery.verify_workflow_responses({"reviewed_controls":[{"activation":None}]}, [])
        control_delivery.verify_workflow_responses({"form":{}}, [])
