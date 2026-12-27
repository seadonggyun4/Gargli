"""Review actual per-batch deployment identities and response receipts on three loopback origins."""
import importlib.util
import json
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from gargli.mcp_tools import ToolSession

import test_deployed_state_flow as deployed


@unittest.skipUnless(importlib.util.find_spec("playwright"), "requires Gargli's Chromium design extra")
class BatchedDeploymentFlow(unittest.TestCase):
    def setUp(self):
        self.site = deployed.DeployedRequiredStates()
        self.site.setUp()
        self.addCleanup(self.site.doCleanups)
        manifest = self.site.manifest
        manifest["requirements"][0]["states"] = [
            state for state in manifest["requirements"][0]["states"] if state["kind"] != "a4"
        ]
        manifest["cases"] = [case for case in manifest["cases"] if case["id"] != "print-state"]
        del self.site.binding["component_set"]["required_routes"]["print-state"]
        manifest["state_batches"] = [
            {"id": "first", "cases": ["initial", "independent"], "timeout_seconds": 60},
            {"id": "second", "cases": ["key-state"], "timeout_seconds": 90},
        ]
        (self.site.root / "manifest.json").write_text(json.dumps(manifest))
        config = self.site.root / "gargli.json"
        config.write_text(json.dumps(self.site.conf))
        self.session = ToolSession(config)

    def submit(self):
        registered = self.session.call("gargli_register", {
            "checklist": {"request": "Implement reviewed forms", "include": ["forms"], "exclude": [], "items": []}
        })
        self.assertEqual(registered["items"], 2)
        preflight = self.session.call("gargli_status", {"preflight": True})
        budget = preflight["budget"]
        # Two Chromium commands plus two pairs of 5-second deployment identity probes.
        self.assertEqual((budget["calls"]["required"], budget["seconds"]["required"]), (6, 170))
        self.assertTrue(all(not site.hits for site in self.site.servers.values()))
        request = {"request_id": "two-reviewed-batches", "contract": registered["contract"],
                   "snapshot": registered["snapshot"]}
        run = self.session.call("gargli_submit", request)
        rows = {row["id"]: row for row in run["result"]["items"]}
        self.assertEqual(set(rows), {"APPLICATION", "INDEPENDENT"})
        audit = run["result"]["receipts"]["live"]
        self.assertEqual(audit["expected_batches"], 2)
        batches = audit["batches"]
        self.assertEqual([(b["ordinal"], b["batch_id"], b["timeout_seconds"]) for b in batches],
                         [(1, "first", 60), (2, "second", 90)],
                         (audit["reason"], [(b["reason"], b["outcome_unknown"]) for b in batches]))
        self.assertEqual({b["plan_sha256"] for b in batches}, {audit["plan_sha256"]})
        self.assertEqual({b["run_id"] for b in batches}, {run["run_id"]})
        hits = {name: tuple(server.hits) for name, server in self.site.servers.items()}
        repeated = self.session.call("gargli_submit", request)
        self.assertEqual(repeated["run_id"], run["run_id"])
        self.assertEqual(self.session.call("gargli_status", {"request_id": request["request_id"]})["result"],
                         run["result"])
        self.assertEqual({name: tuple(server.hits) for name, server in self.site.servers.items()}, hits)
        return run, rows, [b["service_binding"] for b in batches]

    def test_both_batches_share_one_submission_with_fresh_probes_and_actual_response_receipts(self):
        run, rows, proofs = self.submit()
        self.assertEqual(run["current_verdict"], "PASSED", rows)
        used = set()
        routes = self.site.binding["component_set"]["required_routes"]
        for parent in rows.values():
            for state in parent["state_results"]:
                self.assertEqual(state["status"], "PASS", state)
                responses = state["deployment_observation"]["responses"]
                self.assertEqual({r["route"] for r in responses}, set(routes[state["case"]]))
                for response in responses:
                    self.assertNotIn(response["receipt_sha256"], used)
                    used.add(response["receipt_sha256"])
        self.assertEqual(rows["APPLICATION"]["state_results"][1]["different_key_steps"], [])
        for proof in proofs:
            self.assertEqual(proof["before"], proof["after"])
            self.assertEqual(set(proof["before"]["members"]), {"cms", "static", "sis"})
            self.assertEqual(proof["before"]["reason"], "VERIFIED")
        for site in self.site.servers.values():
            self.assertEqual(site.hits.count("/identity"), 4)
        self.assertIn("/screen/key-state", self.site.servers["cms"].hits)

    def test_roll_between_batches_preserves_completely_witnessed_first_requirement(self):
        original = deployed.FixtureHTTP.do_GET

        def switch_instance(handler):
            server = handler.server
            if (server.member["service"] == "sis" and handler.path == "/identity"
                    and server.hits.count("/identity") == 2):
                server.member = {**server.member, "instance": "0" * 64}
            original(handler)

        with patch.object(deployed.FixtureHTTP, "do_GET", switch_instance):
            _, rows, proofs = self.submit()
        self.assertEqual(proofs[0]["before"], proofs[0]["after"])
        self.assertEqual(proofs[1]["before"]["members"]["sis"]["reason"], "MISMATCH")
        self.assertIsNone(proofs[1]["after"])
        self.assertEqual(rows["INDEPENDENT"]["status"], "PASS", rows)
        self.assertEqual(rows["APPLICATION"]["status"], "UNVERIFIED")
        self.assertEqual([s["status"] for s in rows["APPLICATION"]["state_results"]], ["PASS", "UNVERIFIED"])
        self.assertNotIn("/screen/key-state", self.site.servers["cms"].hits)

    def test_valid_signed_response_reused_across_batches_invalidates_both_owners_only(self):
        # The same CSS URL and bytes can legitimately appear on many pages. Replay its genuine first
        # receipt in the next batch, retaining its valid HMAC, exact body digest and request URL.
        reply = deployed.FixtureHTTP.reply
        send_header = deployed.FixtureHTTP.send_header
        shared_path = "/assets/style.css?state=shared"
        first_headers = {}
        transmissions = []

        def shared_stylesheet(handler, body, mime, *, observe=False):
            if (handler.server.member["service"] == "cms"
                    and urlsplit(handler.path).path in ("/screen/initial", "/screen/key-state")):
                body = body.replace(b"/assets/style.css?state=initial", shared_path.encode())
                body = body.replace(b"/assets/style.css?state=key-state", shared_path.encode())
            reply(handler, body, mime, observe=observe)

        def replay_header(handler, name, value):
            if handler.path == shared_path and name in ("X-Fixture-Receipt", "X-Fixture-Signature"):
                saved = first_headers.setdefault(name, value)
                if name == "X-Fixture-Receipt":
                    transmissions.append((value, saved))
                value = saved
            send_header(handler, name, value)

        with patch.object(deployed.FixtureHTTP, "reply", shared_stylesheet), \
                patch.object(deployed.FixtureHTTP, "send_header", replay_header):
            _, rows, proofs = self.submit()
        self.assertEqual(len(transmissions), 2)
        self.assertNotEqual(transmissions[0][0], transmissions[1][0])
        self.assertEqual(transmissions[0][1], transmissions[1][1])
        for proof in proofs:
            self.assertEqual(proof["before"]["reason"], "VERIFIED")
            self.assertEqual(proof["after"]["reason"], "VERIFIED")
        self.assertEqual(rows["INDEPENDENT"]["status"], "PASS", rows)
        self.assertEqual(rows["APPLICATION"]["status"], "UNVERIFIED")
        self.assertEqual([(s["status"], s["code"]) for s in rows["APPLICATION"]["state_results"]],
                         [("UNVERIFIED", "STATE_RESPONSE_REPLAY")] * 2)
