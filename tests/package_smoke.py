"""Exercise the built wheel's CLI and MCP commands outside the checkout."""
import argparse
import hashlib
from email.parser import BytesParser
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tarfile
import tempfile
import zipfile


EXAMPLE_FILES = (
    "gargli.json", "checklist.json", "checks/login_test.py", "product/login.py",
)


def check_artifacts(repo, dist, wheel_dir):
    wheel, = wheel_dir.glob("*.whl")
    sdist, = dist.glob("*.tar.gz")
    pure_modules = {path.relative_to(repo).as_posix() for path in (repo / "gargli").rglob("*.py")}
    payload = pure_modules | {"gargli/layout_probe.cjs", "gargli/design_count_probe.js", "gargli/design_toggle_probe.js"}
    with zipfile.ZipFile(wheel) as archive:
        members = archive.namelist()
        packaged = {name for name in members if ".dist-info/" not in name}
        if packaged != payload or not wheel.name.endswith("-py3-none-any.whl"):
            raise ValueError("wheel payload differs from the Python package and its checker helper")
        for name in payload:
            if archive.read(name) != (repo / name).read_bytes():
                raise ValueError(f"wheel module differs from the checkout: {name}")
        metadata, = [name for name in members if name.endswith(".dist-info/METADATA")]
        record = BytesParser().parsebytes(archive.read(metadata))
        if record["License-Expression"] != "Apache-2.0" or set(record.get_all("Requires-Dist", [])) != {
                'playwright==1.56.0; extra == "design"'}:
            raise ValueError("wheel license or runtime dependencies differ from the package contract")
        for name in ("LICENSE", "NOTICE"):
            member, = [m for m in members if m.endswith(".dist-info/licenses/" + name)]
            if archive.read(member) != (repo / name).read_bytes():
                raise ValueError("wheel license bytes changed")
    sample_files = {f"examples/login/{name}" for name in EXAMPLE_FILES}
    sample_files.update(f"examples/browser/{name}" for name in (
        "gargli.json", "checklist.json", "playwright.config.cjs", "package.json", "package-lock.json", "product/indicator.html",
        "checks/indicator.spec.cjs", "checks/reference.html", "checks/render-reference.cjs",
    ))
    sample_files.add("examples/design-states/collect_screens.py")
    source_files = set()
    old_roots = {"src", "bindings", "include", "build", ".golem", "bench", "cmake", "fuzz",
                 "samples", "plugins", "test_package", "tools", "golem", ".gargli-build"}
    with tarfile.open(sdist, "r:gz") as archive:
        for entry in archive:
            path = PurePosixPath(entry.name)
            relative = PurePosixPath(*path.parts[1:])
            if (path.parts[:1] != (sdist.name.removesuffix(".tar.gz"),)
                    or ".." in path.parts or entry.issym() or entry.islnk()
                    or relative.parts and relative.parts[0] in old_roots
                    or path.suffix in {".c", ".h", ".cpp", ".node", ".so", ".dylib", ".a", ".pyc"}
                    or path.name.startswith(("CMake", "conanfile", "test_golem", "golem_core"))):
                raise ValueError(f"unexpected entry in source archive: {entry.name}")
            if entry.isfile():
                source_files.add(relative.as_posix())
                if relative.as_posix() in sample_files | payload:
                    if archive.extractfile(entry).read() != (repo / relative).read_bytes():
                        raise ValueError(f"source archive example has different bytes: {relative}")
    required = {"LICENSE", "NOTICE", "pyproject.toml", "setup.cfg", "README.md", "README.ko.md",
                "docs/qa.md", "docs/design-states.md", "docs/design-scope.md", "docs/design-toggle-evidence.md", "docs/compose.md", "docs/mcp.md", "docs/progress-aware-repair.ko.md"}
    if not (payload | sample_files | required) <= source_files:
        raise ValueError("source distribution is missing package, notices, guides or examples")
    return wheel, sdist


def smoke(repo, dist, wheel_dir):
    wheel, sdist = check_artifacts(repo, dist, wheel_dir)
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        # Use the base installation for venv creation even when launched via a uv shim.
        subprocess.run([Path(sys.executable).resolve(), "-I", "-m", "venv", "--symlinks",
                        directory / "env"], check=True)
        binaries = directory / "env" / "bin"
        project = directory / "project"
        # Exercise the actual distributed example. Read only its four named files.
        with tarfile.open(sdist, "r:gz") as archive:
            for name in EXAMPLE_FILES:
                target = project / name
                target.parent.mkdir(parents=True, exist_ok=True)
                member = f"{sdist.name.removesuffix('.tar.gz')}/examples/login/{name}"
                target.write_bytes(archive.extractfile(member).read())
        # Do not inherit a path that could load a source checkout instead of the wheel.
        env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "PYTHONHOME"}}
        env["PATH"] = str(binaries) + os.pathsep + os.defpath
        subprocess.run([binaries / "python", "-m", "pip", "--isolated", "install", "--no-index",
                        "--no-deps", wheel], check=True, cwd=directory, env=env)

        def cli(*args):
            stdout = subprocess.check_output([binaries / "gargli", "--config", project / "gargli.json", *args],
                                             cwd=directory, env=env)
            return json.loads(stdout)

        registered = cli("register", project / "checklist.json")
        snapshot = cli("snapshot")
        if snapshot["contract"] != registered["contract"] or snapshot["issue"] is not None:
            raise ValueError("installed CLI did not bind the current contract")
        # Exercise both build-job commands outside the source tree. Model a static
        # release whose delivery service reports the digest of these exact bytes.
        artifact = directory / "release.zip"
        with zipfile.ZipFile(artifact, "w") as bundle:
            bundle.write(project / "product/login.py", arcname="product/login.py")
        artifact_digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        scope = ["--service", "login", "--environment", "staging"]
        captured = cli("build-capture", *scope, "--output", directory / "build.json")
        cli("deployment-bind", *scope, "--capture", directory / "build.json",
            "--capture-sha256", captured["capture_sha256"], "--kind", "static-bundle",
            "--artifact", artifact, "--deployed-digest", "sha256:" + artifact_digest,
            "--output", directory / "identity.json")
        identity = json.loads((directory / "identity.json").read_bytes())["service_identity"]
        if identity != {"service": "login", "environment": "staging", "deployment": artifact_digest,
                        "snapshot": snapshot["snapshot"]} or not cli("preflight")["ready"]:
            raise ValueError("installed build, deployment and preflight commands disagree on the registered target")
        result = cli("submit", "--contract", snapshot["contract"], "--snapshot", snapshot["snapshot"],
                     "--request", "package-smoke")
        status = cli("status", result["run_id"])
        if status["current_verdict"] != "PASSED" or status["state"] != "FINISHED":
            raise ValueError(f"installed CLI did not pass the example: {status}")
        exported = cli("export-run", result["run_id"], "--output",
                       project / ".gargli/exports" / (result["run_id"] + ".json"))
        record_path = project / ".gargli/exports" / (exported["run_id"] + ".json")
        record = json.loads(record_path.read_bytes())
        if not (record["result"] == result["result"] and record["snapshot"] == snapshot["snapshot"]
                and hashlib.sha256(record_path.read_bytes()).hexdigest() == exported["export_sha256"]):
            raise ValueError("installed history export differs from the official run")
        hook = [binaries / "gargli-codex-hook", "--config", project / "gargli.json",
                "--contract", registered["contract"]]
        event = {"hook_event_name": "Stop", "session_id": "installed-package", "cwd": str(project)}
        observed = json.loads(subprocess.check_output(hook, input=json.dumps(event), cwd=directory,
                                                     env=env, text=True, timeout=15))
        if "2/2" not in observed.get("systemMessage", "") or "decision" in observed:
            raise ValueError("installed Stop hook failed to recognize the current pass")
        recovery = directory / "recovered"
        cli("recover-best", result["run_id"], recovery)
        if (recovery / "product/login.py").read_bytes() != (project / "product/login.py").read_bytes():
            raise ValueError("installed CLI did not recover the inspected product")
        # Use a distinct target fingerprint. An identical CLI submission would be
        # deduplicated and would not exercise a fresh checker dispatch over MCP.
        with (project / "product/login.py").open("a", encoding="utf-8") as product:
            product.write("\n# Packaged stdio smoke target\n")
        new_target = cli("snapshot")
        mcp_run = mcp_smoke(binaries, env, project, directory, new_target)
        if mcp_run == status["run_id"] or cli("status", mcp_run)["current_verdict"] != "PASSED":
            raise ValueError("CLI could not inspect the new MCP run")
        print(f"{wheel.name}: CLI, MCP, Stop hook and recovery passed ({status['run_id']}, {mcp_run})")


def mcp_smoke(binaries, env, project, directory, target):
    def request(number, method, params):
        return {"jsonrpc": "2.0", "id": number, "method": method, "params": params}

    checklist = json.loads((project / "checklist.json").read_text())
    submit = {"contract": target["contract"], "snapshot": target["snapshot"], "request_id": "mcp-smoke"}
    requests = [
        request(1, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                  "clientInfo": {"name": "wheel-check", "version": "local"}}),
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        request(2, "tools/list", {}),
        request(3, "tools/call", {"name": "gargli_register", "arguments": {"checklist": checklist}}),
        request(4, "tools/call", {"name": "gargli_status", "arguments": {"preflight": True}}),
        request(5, "tools/call", {"name": "gargli_submit", "arguments": submit}),
        request(6, "tools/call", {"name": "gargli_status", "arguments": {"request_id": "mcp-smoke"}}),
    ]
    wire = "".join(json.dumps(message) + "\n" for message in requests)
    raw = subprocess.check_output([binaries / "gargli-mcp", "--config", project / "gargli.json"],
                                  input=wire, text=True, cwd=directory, env=env, timeout=60)
    answers = [json.loads(line) for line in raw.splitlines()]
    if [a["id"] for a in answers] != [1, 2, 3, 4, 5, 6]:
        raise ValueError("unexpected messages on MCP stdout")
    hello, catalog, register, readiness, checked, status = [a["result"] for a in answers]
    if hello["protocolVersion"] != "2025-11-25" or sorted(t["name"] for t in catalog["tools"]) != [
            "gargli_register", "gargli_status", "gargli_submit"]:
        raise ValueError("installed MCP discovery failed")
    if any(r["isError"] for r in (register, readiness, checked, status)):
        raise ValueError("installed MCP execution failed")
    if not readiness["structuredContent"]["ready"]:
        raise ValueError("installed MCP could not confirm readiness of the local fixture")
    if register["structuredContent"]["snapshot"] != target["snapshot"]:
        raise ValueError("installed MCP and CLI disagreed on the target")
    inspected = status["structuredContent"]
    if inspected["current_verdict"] != "PASSED" or inspected["run_id"] != checked["structuredContent"]["run_id"]:
        raise ValueError("installed MCP status differs from submission")
    return inspected["run_id"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path, help="directory containing exactly one wheel and source archive")
    parser.add_argument("--wheel-dir", type=Path, help="check a directly built wheel against the same source archive")
    args = parser.parse_args()
    smoke(Path(__file__).resolve().parents[1], args.dist.resolve(), (args.wheel_dir or args.dist).resolve())
