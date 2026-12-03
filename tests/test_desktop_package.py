"""Exercise the Claude Desktop release archive from outside the checkout."""
import importlib.util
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
        self.extension = self.temp / "installed extension"
        with zipfile.ZipFile(self.archive) as archive:
            archive.extractall(self.extension)
        self.manifest = json.loads((self.extension / "manifest.json").read_bytes())
        self.project = self.temp / "selected project"
        self.other = self.temp / "other project"
        shutil.copytree(ROOT / "examples/login", self.project)
        shutil.copytree(self.project, self.other)
        # An MCP host may launch in another valid project and inherit its PYTHONPATH.
        (self.other / "gargli.py").write_text('raise RuntimeError("imported from outside the bundle")\n')

    def launch(self, selected, messages, environment=""):
        config = self.manifest["server"]["mcp_config"]
        argv = [arg.replace("${__dirname}", str(self.extension)).replace("${user_config.config}", str(selected))
                .replace("${user_config.design_environment}", str(environment)) for arg in config["args"]]
        wire = "".join(json.dumps(message) + "\n" for message in messages)
        return subprocess.run([sys.executable, *argv], cwd=self.other, env=dict(os.environ, PYTHONPATH=str(self.other)),
                              text=True, input=wire, capture_output=True, timeout=180)

    def exchange(self, calls, environment=""):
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
        result = self.launch(self.project / "gargli.json", messages, environment)
        self.assertEqual(result.returncode, 0, result.stderr)
        replies = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], list(range(1, len(calls) + 3)))
        self.assertEqual(replies[0]["result"]["serverInfo"], {"name": "gargli", "version": self.manifest["version"]})
        self.assertEqual({tool["name"] for tool in replies[1]["result"]["tools"]}, TOOL_NAMES)
        self.assertEqual({tool["name"] for tool in self.manifest["tools"]}, TOOL_NAMES)
        for reply in replies[2:]:
            self.assertFalse(reply["result"]["isError"], reply["result"].get("structuredContent"))
        return [reply["result"] for reply in replies[2:]]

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
            self.assertEqual(set(manifest["user_config"]), {"config", "design_environment"})
            self.assertTrue(manifest["user_config"]["config"]["required"])
            self.assertEqual(manifest["user_config"]["config"]["type"], "file")
            self.assertNotIn("default", manifest["user_config"]["config"])

    def test_packaged_server_uses_only_selected_project(self):
        config = self.manifest["server"]["mcp_config"]
        self.assertEqual(config["command"], "python3")
        self.assertEqual(config["args"], ["-I", "-B", "${__dirname}/scripts/launcher.py",
                                          "--config", "${user_config.config}",
                                          "--design-environment=${user_config.design_environment}"])
        for invalid in ("", "gargli.json", self.extension, self.other / "missing.json"):
            with self.subTest(invalid=invalid):
                result = self.launch(invalid, [])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("absolute path", result.stderr)
                self.assertFalse(result.stdout)
        for invalid in ("relative-venv", self.project):
            with self.subTest(invalid_environment=invalid):
                result = self.launch(self.project / "gargli.json", [], invalid)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("trusted Python virtual environment", result.stderr)

        checklist = json.loads((self.project / "checklist.json").read_bytes())
        [registered] = self.exchange([("gargli_register", {"checklist": checklist})])
        record = registered["structuredContent"]
        submit = {"request_id": "desktop-smoke", "contract": record["contract"], "snapshot": record["snapshot"]}
        checked, status = self.exchange([("gargli_submit", submit), ("gargli_status", {"request_id": "desktop-smoke"})])
        self.assertEqual(checked["structuredContent"]["current_verdict"], "PASSED")
        self.assertEqual(status["structuredContent"]["run_id"], checked["structuredContent"]["run_id"])
        self.assertFalse((self.other / ".gargli").exists())
        self.assertFalse((self.extension / ".gargli").exists())

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "install Gargli's design extra")
    def test_installed_bundle_checks_design_with_selected_environment(self):
        environment = Path(sys.prefix)
        if environment == Path(sys.base_prefix):
            environment = self.temp / "selected design environment"
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", "--system-site-packages", environment],
                           check=True, timeout=60)
        source = self.project / "prototype"
        source.mkdir()
        body = "<main><h1>Orders</h1><button>Submit</button></main>"
        (source / "index.html").write_text('<header role="banner">CMS</header>' + body)
        target = self.project / "product/index.html"
        target.write_text("<style>h1{color:red;letter-spacing:8px}</style>" + body)
        (self.project / "brief.txt").write_text("CMS에 들어갈 시스템이므로 상단 바는 구현하지 마, 나머지는 시안대로 구현해줘")
        path = self.project / "gargli.json"
        config = json.loads(path.read_bytes())
        config["baseline"].extend(["brief.txt", "prototype"])
        config["design"] = {"request": "brief.txt", "reference_root": "prototype", "target_root": "product"}
        path.write_text(json.dumps(config))
        checklist = json.loads((self.project / "checklist.json").read_bytes())
        checklist.update(request="Implement the application", include=["business flows"], exclude=[])
        [registered] = self.exchange([("gargli_register", {"checklist": checklist})], environment)
        record = registered["structuredContent"]
        self.assertEqual({row["id"] for row in record["design_scope"]["excluded"]}, {"topbar"})

        def submit(snapshot, request):
            [reply] = self.exchange([("gargli_submit", {"contract": record["contract"], "snapshot": snapshot,
                                                       "request_id": request})], environment)
            return reply

        wrong = submit(record["snapshot"], "misaligned")
        observed = wrong["structuredContent"]
        self.assertEqual(observed["current_verdict"], "CHANGES_REQUIRED", observed.get("result", {}).get("feedback"))
        self.assertEqual(set(observed["result"]["remaining_items"]), set(record["design_scope"]["required_items"]))
        self.assertTrue(any(block["type"] == "image" for block in wrong["content"]))
        target.write_text(body)
        [status] = self.exchange([("gargli_status", {})], environment)
        fixed = submit(status["structuredContent"]["snapshot"], "repaired")
        self.assertEqual(fixed["structuredContent"]["current_verdict"], "PASSED")


if __name__ == "__main__":
    unittest.main()
