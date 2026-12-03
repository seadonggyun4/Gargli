"""The installed marketplace launcher must select an explicit project per client."""

from contextlib import chdir, redirect_stderr
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from gargli import mcp
from gargli.mcp import Connection
from gargli.mcp_tools import TOOLS, ToolSession

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "gargli"
spec = importlib.util.spec_from_file_location("gargli_plugin_launcher", PLUGIN / "scripts" / "launcher.py")
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class MarketplaceLauncherTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.project = self.directory / "Sample Project"
        shutil.copytree(ROOT / "examples" / "login", self.project)
        self.config = self.project / "gargli.json"
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("GARGLI_CONFIG", None)
        home = patch.object(Path, "home", return_value=self.directory / "home")
        home.start()
        self.addCleanup(home.stop)

    def test_frozen_project_installs_the_engines_design_extra(self):
        manifest = tomllib.loads((PLUGIN / "pyproject.toml").read_text())
        lock = tomllib.loads((PLUGIN / "uv.lock").read_text())
        packages = {package["name"]: package for package in lock["package"]}
        project = manifest["project"]
        engine = packages["gargli"]
        self.assertIn("gargli[design]==" + engine["version"], project["dependencies"])
        self.assertIn({"name": "gargli", "extra": ["design"]},
                      packages[project["name"]]["dependencies"])
        self.assertEqual(engine["source"]["git"].split("#")[-1],
                         manifest["tool"]["uv"]["sources"]["gargli"]["rev"])
        self.assertIn({"name": "playwright"}, engine["optional-dependencies"]["design"])
        core = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
        self.assertIn("playwright==" + packages["playwright"]["version"],
                      core["optional-dependencies"]["design"])

    def test_discovery_without_selection_has_no_project_or_state(self):
        with chdir(self.project):
            session = launcher.selected_session("codex")
            connection = Connection(session)
            connection.request("initialize", {
                "clientInfo": {"name": "test", "version": "1"}, "protocolVersion": "2025-11-25", "capabilities": {},
            })
            connection.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
            self.assertEqual(connection.request("tools/list", {})["tools"], TOOLS)
            for tool in TOOLS:
                response = connection.request("tools/call", {"name": tool["name"], "arguments": {}})
                self.assertTrue(response["isError"])
                self.assertIn("select a reviewed", response["structuredContent"]["detail"])
            self.assertFalse((self.project / ".gargli").exists())

    def test_clients_are_independent_and_clear_revokes_existing_connection(self):
        self.assertEqual(launcher.main(["select", "--client", "codex", "--config", str(self.config)]), 0)
        self.assertIsNone(launcher.selection("claude-code"))
        session = launcher.selected_session("codex")
        checklist = json.loads((self.project / "checklist.json").read_text())
        result = session.call("gargli_register", {"checklist": checklist})
        self.assertEqual(result["contract"], session.call("gargli_status", {})["contract"])
        self.assertEqual(launcher.main(["clear", "--client", "codex"]), 0)
        with self.assertRaisesRegex(ValueError, "selection changed"):
            session.call("gargli_status", {})

    def test_selected_session_recovers_repair_evidence_through_the_wire(self):
        launcher.main(["select", "--client", "codex", "--config", str(self.config)])
        session = launcher.selected_session("codex")
        connection = Connection(session)
        connection.phase = "ready"
        snapshot = {"feedback_resume": {"next_action": "revise"}}
        archived = {"items": []}
        with patch.object(ToolSession, "call", return_value=snapshot), \
             patch.object(ToolSession, "resumed_result", return_value=archived) as recover, \
             patch.object(mcp, "_model_result", wraps=mcp._model_result) as render:
            response = connection.request("tools/call", {"name": "gargli_status", "arguments": {}})
        self.assertFalse(response["isError"])
        recover.assert_called_once_with(snapshot)
        render.assert_called_once_with(snapshot, self.project.resolve() / ".gargli/history.db.repair-evidence",
                                       resumed_result=archived)
        launcher.main(["clear", "--client", "codex"])
        with self.assertRaisesRegex(ValueError, "selection changed"):
            session.resumed_result(snapshot)

    def test_session_does_not_follow_a_different_project_after_selection(self):
        second = self.directory / "another.json"
        second.write_bytes(self.config.read_bytes())
        launcher.main(["select", "--client", "claude-code", "--config", str(self.config)])
        session = launcher.selected_session("claude-code")
        launcher.main(["select", "--client", "claude-code", "--config", str(second)])
        with self.assertRaisesRegex(ValueError, "selection changed"):
            session.call("gargli_status", {})
        self.assertFalse((self.project / ".gargli").exists())

    def test_environment_selection_is_explicit_and_invalid_paths_fail_closed(self):
        launcher.main(["select", "--client", "codex", "--config", str(self.config)])
        for value in ("", "gargli.json", str(self.project), str(self.project / "missing.json")):
            with self.subTest(value=value), patch.dict(os.environ, GARGLI_CONFIG=value):
                with self.assertRaises(ValueError):
                    launcher.selected_session("codex")
        with patch.dict(os.environ, GARGLI_CONFIG=str(self.config)):
            self.assertEqual(launcher.selected_session("claude-code").path, self.config.resolve())
            with redirect_stderr(io.StringIO()):
                self.assertEqual(launcher.main(["clear", "--client", "codex"]), 1)
        self.assertEqual(launcher.selection("codex"), self.config.resolve())

    def test_no_indirect_config_selection_by_symlink(self):
        link = self.project / "redirect.json"
        link.symlink_to(self.config)
        with self.assertRaisesRegex(ValueError, "regular file"):
            launcher.checked_path(str(link))
        record = launcher.selector("codex")
        record.parent.mkdir(parents=True)
        record.symlink_to(self.project / "missing-record")
        with self.assertRaisesRegex(ValueError, "regular file"):
            launcher.selection("codex")


if __name__ == "__main__":
    unittest.main()
