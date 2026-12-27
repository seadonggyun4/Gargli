"""An in-app note is tied to one snapshot but does not grade or reserve a run."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import threading
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gargli.history import History
from gargli.mcp import Connection
from gargli.mcp_tools import ToolSession
from test_in_app_pixels import b64


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "login"


def initialized(session):
    connection = Connection(session)
    message = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-11-25", "capabilities": {},
        "clientInfo": {"name": "in-app-test", "version": "1"},
    }}
    assert "result" in connection.handle(message)
    connection.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    return connection


class InAppObservationsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "project"
        shutil.copytree(EXAMPLE, self.root)
        self.config = self.root / "gargli.json"
        self.checklist = json.loads((self.root / "checklist.json").read_bytes())
        self.session = ToolSession(self.config, in_app_only=True)
        self.state = self.root / ".gargli" / "history.db"

        # All cases in this file must remain browser-, checker- and network-free.
        for name in ("subprocess.Popen", "socket.socket.connect", "socket.socket.connect_ex"):
            guard = patch(name, side_effect=AssertionError("unexpected host or checker execution"))
            guard.start()
            self.addCleanup(guard.stop)

    def register(self):
        result = self.session.call("gargli_register", {"checklist": self.checklist})
        return {key: result[key] for key in ("contract", "snapshot")}

    def arguments(self, **changes):
        return {
            **self.register(), "request_id": "in-app-amount-boundary",
            "observations": [{"item_id": "AUTH-01", "state": "valid", "kind": "visible_value",
                              "observed": "display showed 1500 after input"}], **changes,
        }

    def official_rows(self):
        with closing(sqlite3.connect(self.state)) as db:
            return {table: db.execute(f"SELECT * FROM {table}").fetchall()
                    for table in ("lineages", "contracts", "requests", "runs")}

    def lookup(self, request_id):
        return self.session.call("gargli_status", {"observation_request_id": request_id})

    def test_wire_inventory_and_submit_rejection_before_opening_history(self):
        for session, third_tool in ((self.session, "gargli_observe"),
                                    (ToolSession(self.config), "gargli_submit")):
            with self.subTest(third_tool=third_tool):
                conn = initialized(session)
                tools = conn.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
                self.assertCountEqual([t["name"] for t in tools], ["gargli_register", "gargli_status", third_tool])
                forbidden = "gargli_submit" if third_tool == "gargli_observe" else "gargli_observe"
                reply = conn.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                     "params": {"name": forbidden, "arguments": {}}})
                self.assertIn("error", reply)
                with self.assertRaises(ValueError):
                    session.call(forbidden, {"contract": "a"*64, "snapshot": "b"*64, "request_id": "blocked"})
        self.assertFalse(self.state.exists())

    def test_independent_host_proof_limits_retrieval_and_official_budget(self):
        args = self.arguments()
        for kind in ("print_job", "deployment_response", "pixel_sample", "key_result", "focus"):
            row = dict(args["observations"][0], kind=kind, observed=f"synthetic {kind}")
            if kind == "pixel_sample":
                row["capture_sha256"] = "a"*64
            args["observations"].append(row)
        budget = History(self.state, readonly=True).time_budget("login-api")
        history = self.official_rows()
        receipt = self.session.call("gargli_observe", args)
        for name in ("contract", "snapshot", "request_id"):
            self.assertEqual(receipt[name], args[name])
        self.assertEqual(receipt["observations"], [dict(row, state_binding="CLIENT_LABEL")
                                                  for row in args["observations"]])
        self.assertEqual(receipt["official_outcome"], "NOT_RUN")
        self.assertEqual(receipt["source"], "AGENT_REPORTED")
        self.assertEqual(receipt["grading_effect"], "NONE")
        self.assertRegex(receipt["receipt_sha256"], "^[0-9a-f]{64}$")
        for kind in ("print_job", "deployment_response", "pixel_sample"):
            self.assertEqual(receipt["evidence_availability"][kind], "HOST_PROOF_UNAVAILABLE")
        self.assertEqual(self.session.call("gargli_observe", args), receipt)
        self.assertEqual(self.lookup(args["request_id"]), receipt)
        self.assertEqual(History(self.state, readonly=True).time_budget("login-api"), budget)
        self.assertEqual(self.official_rows(), history)
        with self.assertRaises(ValueError):
            self.session.call("gargli_status", {"request_id": args["request_id"]})

    def test_changed_target_and_conflicting_notes_cannot_overwrite_historical_receipt(self):
        args = self.arguments()
        receipt = self.session.call("gargli_observe", args)
        with self.assertRaises(ValueError):
            self.session.call("gargli_observe", dict(args, observations=[dict(args["observations"][0],
                                                                             observed="changed")]))
        product = self.root / "product" / "login.py"
        product.write_text(product.read_text() + "\n# new product build\n")
        current = self.session.call("gargli_status", {})
        self.assertNotEqual(current["snapshot"], args["snapshot"])
        with self.assertRaises(ValueError):
            self.session.call("gargli_observe", dict(args, request_id="late-old-snapshot"))
        with self.assertRaises(ValueError):
            self.session.call("gargli_observe", dict(args, snapshot=current["snapshot"]))
        self.assertEqual(self.lookup(args["request_id"]), receipt)
        with self.assertRaises(ValueError):
            self.lookup("late-old-snapshot")

    def test_no_unregistered_item_spoofed_authority_or_unreviewed_artifact_path(self):
        args = self.arguments()
        sample = args["observations"][0]
        for rows in ([], [sample, sample], [dict(sample, item_id="NOT-IN-CONTRACT")],
                     [dict(sample, status="PASS")], [dict(sample, kind="official_result")],
                     [dict(sample, kind="deployment_response", capture_sha256="a"*64)],
                     [dict(sample, kind="pixel_sample", capture_sha256="bad")],
                     [dict(sample, kind="print_job", file_path="/some/job.pdf")],
                     [dict(sample, observed="x"*513)]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.session.call("gargli_observe", dict(args, observations=rows))
        with self.assertRaises(ValueError):
            self.session.call("gargli_observe", dict(args, contract="c"*64))
        with self.assertRaises(ValueError):
            self.lookup(args["request_id"])
        self.assertEqual(self.official_rows()["runs"], [])

    def test_concurrent_writers_bind_a_request_to_only_one_batch(self):
        args = self.arguments()
        gate = threading.Barrier(4)
        def record(number):
            session = ToolSession(self.config, in_app_only=True)
            observed = dict(args["observations"][0], observed=f"candidate {number % 2}")
            gate.wait(timeout=10)
            try:
                return session.call("gargli_observe", dict(args, observations=[observed]))
            except ValueError:
                return None

        with ThreadPoolExecutor(4) as pool:
            saved = [r for r in pool.map(record, range(4)) if r is not None]
        self.assertEqual(len(saved), 2)
        self.assertEqual(saved[0], saved[1])
        self.assertEqual(self.lookup(args["request_id"]), saved[0])
        self.assertEqual(self.official_rows()["requests"], [])

    def test_multiple_batches_preserve_the_same_request_and_each_state(self):
        first = self.arguments(batch_id="amount-before")
        second = dict(first, batch_id="option-after",
                      observations=[dict(first["observations"][0], kind="key_result",
                                         observed="Space toggled the option indicator")])
        for batch in (first, second):
            saved = self.session.call("gargli_observe", batch)
            lookup = {"observation_request_id": first["request_id"], "observation_batch_id": batch["batch_id"]}
            self.assertEqual(self.session.call("gargli_status", lookup), saved)
            self.assertEqual(saved["batch_id"], batch["batch_id"])
            self.assertEqual(saved["request_id"], first["request_id"])
        overview = self.lookup(first["request_id"])
        self.assertEqual(overview["batch_count"], 2)
        self.assertCountEqual([b["batch_id"] for b in overview["batches"]], ["amount-before", "option-after"])
        with self.assertRaises(ValueError):
            self.session.call("gargli_observe", dict(second, batch_id=first["batch_id"]))
        self.assertEqual(self.official_rows()["requests"], [])

    def test_request_name_cannot_link_different_official_snapshots_in_either_order(self):
        args = self.arguments()
        self.session.call("gargli_observe", args)
        history = History(self.state)
        dispatch, old = history.begin("login-api", args["contract"], args["request_id"], "a"*64)
        self.assertTrue(dispatch)
        # This simulated reservation has the same name but belongs to another snapshot.
        restored = self.lookup(args["request_id"])
        self.assertIsNone(restored["linked_run_id"])
        self.assertEqual(restored["official_outcome"], "NOT_RUN")
        self.assertEqual(history.status(old["run_id"])["input_digest"], "a"*64)
        with self.assertRaises(ValueError):
            self.session.call("gargli_observe", dict(args, batch_id="late-conflict"))

    def test_an_exact_formal_request_can_be_linked_but_does_not_gain_a_verdict(self):
        args = self.arguments()
        history = History(self.state)
        dispatch, pending = history.begin("login-api", args["contract"], args["request_id"], args["snapshot"])
        self.assertTrue(dispatch)
        original = self.official_rows()
        receipt = self.session.call("gargli_observe", args)
        self.assertEqual(receipt["linked_run_id"], pending["run_id"])
        self.assertEqual(receipt["official_outcome"], "SEE_LINKED_RUN")
        self.assertEqual(receipt["grading_effect"], "NONE")
        self.assertEqual(self.official_rows(), original)

    def test_note_must_use_the_frozen_state_of_its_own_design_requirement(self):
        base = {"region": "body", "reference": "checks/form.html", "target": "product/form.html",
                "reference_selector": "main", "target_selector": "main",
                "viewport": {"width": 1280, "height": 800}, "max_changed_fraction": 0}
        html = "<html><body><main><p>Receipt</p></main></body></html>"
        for relative in ("checks/form.html", "product/form.html"):
            (self.root / relative).write_text(html)
        manifest = {"regions": [{"id": "body", "label": "Receipt", "aliases": []}],
                    "cases": [dict(base, id="form-case", state="initial"),
                              dict(base, id="other-case", state="other")],
                    "requirements": [{"id": "FORM", "states": [{"case": "form-case", "kind": "screen"}]},
                                     {"id": "OTHER", "states": [{"case": "other-case", "kind": "screen"}]}]}
        (self.root / "checks/views.json").write_text(json.dumps(manifest))
        (self.root / "checks/request.txt").write_text("Build the receipt.")
        (self.root / "checks/states.py").write_text("raise AssertionError('checker ran')")
        config = json.loads(self.config.read_bytes())
        config["design"] = {"request": "checks/request.txt", "manifest": "checks/views.json",
                            "state_checker": "states"}
        config["checkers"]["states"] = dict(config["checkers"]["login"],
                                             argv=["python3", "-I", "-B", "checks/states.py"])
        self.config.write_text(json.dumps(config))
        self.checklist.update(request="Build the receipt.", include=["receipt"], exclude=[])
        self.session = ToolSession(self.config, in_app_only=True)
        note = {"item_id": "FORM", "state": "form-case", "kind": "focus", "observed": "input is focused"}
        args = self.arguments(observations=[note])
        saved = self.session.call("gargli_observe", args)
        self.assertEqual(saved["official_outcome"], "NOT_RUN")
        self.assertEqual(saved["observations"][0]["state_binding"], "DECLARED")
        for wrong in ("other-case", "undeclared-case"):
            with self.subTest(state=wrong), self.assertRaises(ValueError):
                self.session.call("gargli_observe", dict(args, request_id="other",
                                                         observations=[dict(note, state=wrong)]))

    def test_another_task_sharing_the_database_cannot_read_or_overwrite_notes(self):
        args = self.arguments()
        receipt = self.session.call("gargli_observe", args)
        config = json.loads(self.config.read_bytes())
        config["task"] = "separate-login"
        other_config = self.root / "separate.json"
        other_config.write_text(json.dumps(config))
        other = ToolSession(other_config, in_app_only=True)
        registered = other.call("gargli_register", {"checklist": self.checklist})
        with self.assertRaises(ValueError):
            other.call("gargli_status", {"observation_request_id": args["request_id"]})
        other_note = other.call("gargli_observe", dict(args, contract=registered["contract"]))
        self.assertNotEqual(other_note["receipt_sha256"], receipt["receipt_sha256"])
        self.assertEqual(other_note["task"], "separate-login")
        self.assertEqual(self.lookup(args["request_id"]), receipt)

    def test_key_result_accepts_only_a_reported_key_and_complete_before_after_values(self):
        args = self.arguments()
        note = dict(args["observations"][0], kind="key_result")
        interaction = {"key": "Space", "before": "Option off", "after": "Option on"}
        for row in (dict(note, kind="focus", interaction=interaction),
                    dict(note, interaction={"key": "Space", "before": "Off"}),
                    dict(note, interaction=dict(interaction, source="host")),
                    dict(note, interaction=dict(interaction, key="x"*33)),
                    dict(note, interaction=dict(interaction, after="x"*257))):
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.session.call("gargli_observe", dict(args, observations=[row]))
        receipt = self.session.call("gargli_observe", dict(args, observations=[dict(note, interaction=interaction)]))
        self.assertEqual(receipt["observations"][0]["interaction"], interaction)
        self.assertEqual(receipt["observations"][0]["state_binding"], "CLIENT_LABEL")
        self.assertEqual(receipt["evidence_availability"]["key_result"], "AGENT_REPORTED")
        self.assertEqual(self.lookup(args["request_id"]), receipt)

    def test_pixel_pair_wire_response_and_disk_retain_measurements_only(self):
        args = self.arguments()
        reference = b64([bytes.fromhex("000102ff000102ff")])
        target = b64([bytes.fromhex("000102ff000103ff")])
        note = dict(args["observations"][0], kind="pixel_sample",
                    pixel_pair={"reference_png": reference, "target_png": target})
        conn = initialized(self.session)

        def submit(row, batch):
            response = conn.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                    "params": {"name": "gargli_observe",
                                               "arguments": dict(args, observations=[row], batch_id=batch)}})
            return response["result"]

        done = submit(note, "aligned")
        self.assertFalse(done["isError"], done)
        receipt = done["structuredContent"]
        measurement = receipt["observations"][0]["pixel_comparison"]
        self.assertEqual(measurement["changed_pixels"], 1)
        self.assertEqual(measurement["total_pixels"], 2)
        self.assertEqual(measurement["difference_bounds"], {"x": 1, "y": 0, "width": 1, "height": 1})
        self.assertEqual(receipt["official_outcome"], "NOT_RUN")
        self.assertEqual(self.lookup(args["request_id"]), receipt)
        for encoded in (reference, target):
            self.assertNotIn(encoded, json.dumps(done))
            self.assertNotIn(encoded.encode(), self.state.read_bytes())
        mismatched = dict(note, pixel_pair={"reference_png": reference, "target_png": b64([bytes(4)])})
        self.assertTrue(submit(mismatched, "wrong-size")["isError"])
        with self.assertRaises(ValueError):
            self.session.call("gargli_status", {"observation_request_id": args["request_id"],
                                                "observation_batch_id": "wrong-size"})
