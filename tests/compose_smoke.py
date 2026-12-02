"""Exercise registry-free build and response provenance on a disposable Linux CI runner."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]
SERVICE = "preview"
ENVIRONMENT = "ci"
PLATFORM = "linux/amd64"

# Both sides of the HTTP exchange run in the selected container's loopback
# namespace. The image needs no base image, network access, shell or utilities.
SERVER = '''package main

import (
    "fmt"
    "io"
    "log"
    "net/http"
    "os"
    "time"
)

func main() {
    const address = "127.0.0.1:8080"
    if len(os.Args) == 2 && os.Args[1] == "read" {
        client := http.Client{Timeout: 3 * time.Second}
        response, err := client.Get("http://" + address + "/value")
        if err != nil { log.Fatal(err) }
        defer response.Body.Close()
        if response.StatusCode != 200 { log.Fatal(response.Status) }
        if _, err = io.Copy(os.Stdout, response.Body); err != nil { log.Fatal(err) }
        return
    }
    http.HandleFunc("/value", func(w http.ResponseWriter, r *http.Request) {
        fmt.Fprint(w, "compose fixture")
    })
    log.Fatal(http.ListenAndServe(address, nil))
}
'''


def output(*args, **kwargs):
    return subprocess.check_output(args, text=True, timeout=120, **kwargs).strip()


def cli(repo, config, *args, expected_exit=0):
    completed = subprocess.run([sys.executable, "-m", "gargli", "--config", config, *args],
                               cwd=repo, text=True, stdout=subprocess.PIPE, timeout=100)
    if completed.returncode != expected_exit:
        raise AssertionError(f"{args[0]} exited {completed.returncode}: {completed.stdout}")
    return json.loads(completed.stdout)


def compose(root):
    return [*DOCKER, "compose", "--project-name", root.name, "--file", root / "compose.yaml"]


def inspect_live(root, folder):
    service_id = output(*compose(root), "ps", "-q", SERVICE)
    if not re.fullmatch("[0-9a-f]{12,64}", service_id):
        raise AssertionError("expected exactly one running Compose container")
    container = json.loads(output(*DOCKER, "container", "inspect", service_id))
    (folder / "container.json").write_text(json.dumps(container))
    image = output(*DOCKER, "image", "inspect", container[0]["Image"])
    (folder / "image.json").write_text(image)
    return container[0]


def observe(repo, root, binding_digest):
    with TemporaryDirectory(dir=root) as temp:
        folder = Path(temp)
        container = inspect_live(root, folder)
        envelope = cli(repo, root / "gargli.json", "compose-observe", "--binding", root / "binding.json",
                       "--binding-sha256", binding_digest, "--image-inspect", folder / "image.json",
                       "--container-inspect", folder / "container.json")
        return container["Id"], envelope


def checker(repo, root, binding_digest):
    container_id, before = observe(repo, root, binding_digest)
    if os.environ["GARGLI_SERVICE_PHASE"] == "identity":
        return before
    assert os.environ["GARGLI_SERVICE_PHASE"] == "check"
    value = output(*DOCKER, "exec", container_id, "/fixture", "read")
    after_id, after = observe(repo, root, binding_digest)
    row = {"id": "value", "observed": value, "status": "PASS" if value == "compose fixture" else "FAIL"}
    if container_id == after_id and before == after and "service_identity" in before:
        row.update(before)
    if (root / "hold-response").is_file():
        (root / "response-observed").touch()
        deadline = time.monotonic() + 35
        while not (root / "release-response").is_file():
            if time.monotonic() >= deadline:
                raise TimeoutError("test controller did not release the response")
            time.sleep(0.05)
    return {"cases": [row]}


def exercise(repo, root, tag):
    src = root / "src"
    checks = root / "checks"
    context = root / "context"
    for folder in (src, checks, context):
        folder.mkdir()
    (src / "main.go").write_text(SERVER)
    (src / "Dockerfile").write_text('FROM scratch\nCOPY fixture /fixture\nENTRYPOINT ["/fixture"]\n')
    shutil.copyfile(__file__, checks / "checker.py")
    config = root / "gargli.json"
    settings = {"root": ".", "task": "compose-ci", "environment": ENVIRONMENT, "target": ["src"],
                "baseline": ["checks"], "checkers": {}}
    config.write_text(json.dumps(settings))
    labels = ["--service", SERVICE, "--environment", ENVIRONMENT]
    capture = root / "capture.json"
    captured = cli(repo, config, "build-capture", *labels, "--output", capture)
    go_env = {**os.environ, "CGO_ENABLED": "0", "GOOS": "linux", "GOARCH": "amd64", "GO111MODULE": "off",
              "GOTOOLCHAIN": "local", "GOPROXY": "off", "GOSUMDB": "off"}
    output("go", "build", "-trimpath", "-o", context / "fixture", src / "main.go", env=go_env)
    shutil.copyfile(src / "Dockerfile", context / "Dockerfile")
    metadata = root / "build-metadata.json"
    output(*DOCKER, "buildx", "build", "--builder", "default", "--load", "--platform", PLATFORM,
           "--network=none", "--pull=false", "--provenance=false", "--metadata-file", metadata,
           "--tag", tag, context)
    config_id = json.loads(metadata.read_text())["containerimage.config.digest"]
    assert re.fullmatch("sha256:[0-9a-f]{64}", config_id)
    assert config_id == output(*DOCKER, "image", "inspect", "--format", "{{.Id}}", tag)
    iidfile = root / "image.iid"
    iidfile.write_text(config_id + "\n")
    artifact = root / "image.tar"
    output(*DOCKER, "image", "save", "--output", artifact, tag)
    output(*compose(root), "up", "--detach", "--no-build", "--pull", "never")
    started = inspect_live(root, root)
    assert started["Image"] == config_id
    bound = cli(repo, config, "compose-bind", *labels, "--compose-project", root.name,
                "--compose-service", SERVICE, "--platform", PLATFORM, "--capture", capture,
                "--capture-sha256", captured["capture_sha256"], "--artifact", artifact, "--iidfile", iidfile,
                "--image-inspect", root / "image.json", "--container-inspect", root / "container.json",
                "--output", root / "binding.json")
    identity = bound["service_identity"]
    assert identity["snapshot"] == captured["snapshot"] and identity["deployment"] == config_id[7:]
    assert identity["deployment_kind"] == "docker-compose-image-config"
    binding = {name: value for name, value in identity.items() if name != "snapshot"}
    settings["checkers"]["remote"] = {
        "argv": [sys.executable, "-I", "-B", "checks/checker.py", "--checker", str(repo), bound["binding_sha256"]],
        "format": "cases-json", "version": "1", "target_mode": "external-service", "timeout_seconds": 60,
        "service_binding": {**binding, "probe_timeout_seconds": 15},
    }
    config.write_text(json.dumps(settings))
    checklist = root / "checklist.json"
    definition = {"request": "Check the running fixture", "include": ["API"], "exclude": [], "items": [
        {"id": "value", "checker": "remote", "case": "value", "expectation": "value is compose fixture",
         "basis": "fixture specification", "evidence_requirements": ["case_result"]}]}
    checklist.write_text(json.dumps(definition))
    registered = cli(repo, config, "register", checklist)
    snapshot = cli(repo, config, "snapshot")["snapshot"]
    assert snapshot == captured["snapshot"]

    def submit(contract, request, expected_exit):
        return cli(repo, config, "submit", "--contract", contract, "--snapshot", snapshot,
                   "--request", request, expected_exit=expected_exit)

    stable = submit(registered["contract"], "stable", 0)
    assert stable["current_verdict"] == "PASSED", stable
    row, = stable["result"]["items"]
    assert row["status"] == "PASS" and row["observed"] == "compose fixture", row
    assert row["service_attribution"] == {"reason": "VERIFIED", "identity": identity}, row
    receipt = stable["result"]["receipts"]["remote"]["service_binding"]
    assert receipt["before"] == receipt["after"] == {"reason": "VERIFIED", "identity": identity}, receipt
    print("Stable instance: verified loopback HTTP response, build and both runtime observations.")

    # A second test contract permits another observation of the same built tree.
    definition["request"] = "Check for an instance restart after inspecting the response"
    checklist.write_text(json.dumps(definition))
    revised = cli(repo, config, "revise", checklist, "--previous", registered["contract"],
                  "--reason", "exercise restart detection on this disposable service")
    (root / "hold-response").touch()
    with ThreadPoolExecutor(max_workers=1) as worker:
        pending = worker.submit(submit, revised["contract"], "restarted", 1)
        try:
            deadline = time.monotonic() + 35
            while not (root / "response-observed").is_file():
                if pending.done():
                    raise AssertionError(f"submission ended before the restart: {pending.result()}")
                if time.monotonic() >= deadline:
                    raise TimeoutError("fixture did not finish reading its own HTTP response")
                time.sleep(0.05)
            output(*DOCKER, "restart", "--time", "1", started["Id"])
            restarted = inspect_live(root, root)
            assert restarted["Id"] == started["Id"] and restarted["Image"] == started["Image"]
            assert restarted["State"]["StartedAt"] != started["State"]["StartedAt"]
        finally:
            (root / "release-response").touch()
        changed = pending.result(timeout=55)
    item, = changed["result"]["items"]
    assert item["status"] == "UNVERIFIED" and item["code"] == "SERVICE_SNAPSHOT_INSTANCE_CHANGED", changed
    receipt = changed["result"]["receipts"]["remote"]["service_binding"]
    assert receipt["before"]["identity"] == identity
    after = receipt["after"]["identity"]
    assert after["instance"] != identity["instance"] and after["deployment"] == identity["deployment"], receipt
    print("Same-image restart: unchanged container/image IDs, new StartedAt, prior HTTP verdict withheld.")


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true" or (
            os.environ.get("GARGLI_RUNNER_ENVIRONMENT") != "github-hosted"):
        raise SystemExit("This smoke test requires a disposable GitHub-hosted Linux runner.")
    repo = Path(__file__).resolve().parents[1]
    with TemporaryDirectory() as temporary:
        root = Path(temporary).resolve() / ("gargli-ci-" + uuid4().hex)
        root.mkdir()
        tag = root.name + ":local"
        (root / "compose.yaml").write_text(json.dumps({"services": {SERVICE: {
            "image": tag, "network_mode": "none", "pull_policy": "never"}}}))
        try:
            exercise(repo, root, tag)
        finally:
            output(*compose(root), "down", "--timeout", "2")
            assert not output(*DOCKER, "ps", "-aq", "--filter", "label=com.docker.compose.project=" + root.name)
            images = output(*DOCKER, "image", "ls", "--quiet", tag)
            if images:
                output(*DOCKER, "image", "rm", tag)


if __name__ == "__main__":
    if sys.platform != "linux":
        raise SystemExit("This smoke test requires a disposable GitHub-hosted Linux runner.")
    if len(sys.argv) == 4 and sys.argv[1] == "--checker":
        print(json.dumps(checker(Path(sys.argv[2]), Path.cwd(), sys.argv[3])))
    else:
        main()
