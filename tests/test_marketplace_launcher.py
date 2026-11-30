"""The installed marketplace launcher must select an explicit project per client."""

from contextlib import chdir, redirect_stderr
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from gargli.mcp import Connection
from gargli.mcp_tools import TOOLS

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

    def test_discovery_without_selection_has_no_project_or_state(self):
        with chdir(self.project):
            session = launcher.SelectedSession("codex")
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
        session = launcher.SelectedSession("codex")
        checklist = json.loads((self.project / "checklist.json").read_text())
        result = session.call("gargli_register", {"checklist": checklist})
        self.assertEqual(result["contract"], session.call("gargli_status", {})["contract"])
        self.assertEqual(launcher.main(["clear", "--client", "codex"]), 0)
        with self.assertRaisesRegex(ValueError, "selection changed"):
            session.call("gargli_status", {})

    def test_session_does_not_follow_a_different_project_after_selection(self):
        second = self.directory / "another.json"
        second.write_bytes(self.config.read_bytes())
        launcher.main(["select", "--client", "claude-code", "--config", str(self.config)])
        session = launcher.SelectedSession("claude-code")
        launcher.main(["select", "--client", "claude-code", "--config", str(second)])
        with self.assertRaisesRegex(ValueError, "selection changed"):
            session.call("gargli_status", {})
        self.assertFalse((self.project / ".gargli").exists())

    def test_environment_selection_is_explicit_and_invalid_paths_fail_closed(self):
        launcher.main(["select", "--client", "codex", "--config", str(self.config)])
        for value in ("", "gargli.json", str(self.project), str(self.project / "missing.json")):
            with self.subTest(value=value), patch.dict(os.environ, GARGLI_CONFIG=value):
                with self.assertRaises(ValueError):
                    launcher.SelectedSession("codex")
        with patch.dict(os.environ, GARGLI_CONFIG=str(self.config)):
            self.assertEqual(launcher.SelectedSession("claude-code").path, self.config.resolve())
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
