"""Exercise the Claude Desktop release archive from outside the checkout."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
TOOL_NAMES = {"gargli_register", "gargli_submit", "gargli_status"}


def build(output):
    result = subprocess.run(
        [sys.executable, "-I", "-B", ROOT / "scripts/build_desktop.py", "--output-dir", output],
        check=True, capture_output=True, text=True, cwd=output.parent, timeout=30,
    )
    return Path(result.stdout.strip())


class DesktopPackageTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.archive = build(self.temp / "dist")

    def test_reproducible_and_exact_source_bytes(self):
        self.assertEqual(self.archive.read_bytes(), build(self.temp / "second").read_bytes())
        sources = {
            "manifest.json": ROOT / "packaging/desktop/manifest.json",
            "scripts/launcher.py": ROOT / "packaging/desktop/launcher.py",
            "assets/icon.png": ROOT / "plugins/gargli/assets/icon.png",
            "gargli/layout_probe.cjs": ROOT / "gargli/layout_probe.cjs",
            "gargli/design_toggle_probe.js": ROOT / "gargli/design_toggle_probe.js",
            "gargli/design_count_probe.js": ROOT / "gargli/design_count_probe.js",
            "LICENSE": ROOT / "LICENSE",
            "NOTICE": ROOT / "NOTICE",
        }
        sources.update({p.relative_to(ROOT).as_posix(): p for p in (ROOT / "gargli").rglob("*.py")})
        with zipfile.ZipFile(self.archive) as archive:
            self.assertCountEqual(archive.namelist(), sources)
            for entry in archive.infolist():
                with self.subTest(member=entry.filename):
                    self.assertTrue(stat.S_ISREG(entry.external_attr >> 16))
                    self.assertEqual(archive.read(entry), sources[entry.filename].read_bytes())
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(self.archive.name, f"gargli-{manifest['version']}.mcpb")
            self.assertEqual(set(manifest["user_config"]), {"config"})
            self.assertTrue(manifest["user_config"]["config"]["required"])
            self.assertEqual(manifest["user_config"]["config"]["type"], "file")
            self.assertNotIn("default", manifest["user_config"]["config"])

    def test_packaged_server_uses_only_selected_project(self):
        extension = self.temp / "installed extension"
        with zipfile.ZipFile(self.archive) as archive:
            archive.extractall(extension)
        manifest = json.loads((extension / "manifest.json").read_bytes())
        config = manifest["server"]["mcp_config"]
        self.assertEqual(config["command"], "python3")
        self.assertEqual(config["args"], ["-I", "-B", "${__dirname}/scripts/launcher.py",
                                          "--config", "${user_config.config}"])

        project = self.temp / "selected project"
        other = self.temp / "other project"
        shutil.copytree(ROOT / "examples/login", project)
        shutil.copytree(project, other)
        # An MCP host may start in another valid project and inherit its PYTHONPATH.
        (other / "gargli.py").write_text('raise RuntimeError("imported from outside the bundle")\n')
        env = dict(os.environ, PYTHONPATH=str(other))
        args = [arg.replace("${__dirname}", str(extension)) for arg in config["args"]]

        def launch(selected, messages):
            argv = [arg.replace("${user_config.config}", str(selected)) for arg in args]
            wire = "".join(json.dumps(message) + "\n" for message in messages)
            return subprocess.run([sys.executable, *argv], cwd=other, env=env, text=True,
                                  input=wire, capture_output=True, timeout=30)

        for invalid in ("", "gargli.json", extension, other / "missing.json"):
            with self.subTest(invalid=invalid):
                result = launch(invalid, [])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("absolute path", result.stderr)
                self.assertFalse(result.stdout)

        def exchange(calls):
            messages = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                            "clientInfo": {"name": "desktop-fixture", "version": "1"}}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            ]
            for seq, (name, arguments) in enumerate(calls, start=3):
                messages.append({"jsonrpc": "2.0", "id": seq, "method": "tools/call",
                                 "params": {"name": name, "arguments": arguments}})
            result = launch(project / "gargli.json", messages)
            self.assertEqual(result.returncode, 0, result.stderr)
            replies = [json.loads(line) for line in result.stdout.splitlines()]
            self.assertEqual([r["id"] for r in replies], list(range(1, len(calls) + 3)))
            self.assertEqual(replies[0]["result"]["serverInfo"], {"name": "gargli", "version": manifest["version"]})
            self.assertEqual({tool["name"] for tool in replies[1]["result"]["tools"]}, TOOL_NAMES)
            self.assertEqual({tool["name"] for tool in manifest["tools"]}, TOOL_NAMES)
            for reply in replies[2:]:
                self.assertFalse(reply["result"]["isError"], reply)
            return [reply["result"]["structuredContent"] for reply in replies[2:]]

        [registered] = exchange([("gargli_register", {"checklist": json.loads((project / "checklist.json").read_bytes())})])
        submit = {"request_id": "desktop-smoke", "contract": registered["contract"], "snapshot": registered["snapshot"]}
        checked, status = exchange([("gargli_submit", submit), ("gargli_status", {"request_id": "desktop-smoke"})])
        self.assertEqual(checked["current_verdict"], "PASSED")
        self.assertEqual(status["run_id"], checked["run_id"])
        self.assertFalse((other / ".gargli").exists())
        self.assertFalse((extension / ".gargli").exists())


if __name__ == "__main__":
    unittest.main()
