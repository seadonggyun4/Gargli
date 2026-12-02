"""Build and deploy integration uses disposable files; it needs no registry or server."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gargli import deployment, inputs


def sha(data):
    return hashlib.sha256(data).hexdigest()


def raw_manifest(*, index=False):
    descriptor = {"mediaType": "application/vnd.oci.image.config.v1+json", "size": 5, "digest": "sha256:" + "c" * 64}
    obj = {"schemaVersion": 2}
    if index:
        obj.update(mediaType="application/vnd.oci.image.index.v1+json",
                   manifests=[{**descriptor, "mediaType": "application/vnd.oci.image.manifest.v1+json"}])
    else:
        obj.update(mediaType="application/vnd.oci.image.manifest.v1+json", config=descriptor, layers=[])
    return json.dumps(obj, indent=2).encode() + b"\n"


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.src = self.base / "checkout"
        self.src.mkdir()
        (self.src / "src").mkdir()
        (self.src / "checks").mkdir()
        self.product = self.src / "src/page.txt"
        self.product.write_text("hello world")
        self.settings = {"task": "example", "root": "checkout", "target": ["src"], "baseline": ["checks"],
                         "environment": "CI fixture", "checkers": {}}
        self.config = self.base / "gargli.json"
        self.config.write_text(json.dumps(self.settings))
        self.capture = self.base / "start.json"
        self.output = self.base / "identity.json"
        self.artifact = self.base / "delivery"
        self.labels = {"service": "my-app", "environment": "staging"}

    def start(self):
        return deployment.build_capture(self.config, **self.labels, output=self.capture)

    def bind(self, start, *, kind="static-bundle", **options):
        fields = {**self.labels, "capture": self.capture, "capture_sha256": start["capture_sha256"], "kind": kind,
                  "artifact": self.artifact, "deployed_digest": "sha256:" + sha(self.artifact.read_bytes()),
                  "output": self.output, **options}
        return deployment.deployment_bind(self.config, **fields)

    def test_cli_commands_record_build_and_exact_static_delivery(self):
        parser = argparse.ArgumentParser()
        parser.add_argument("--config", type=Path)
        deployment.add_commands(parser.add_subparsers(dest="action"))
        common = ["--config", str(self.config)]
        labels = ["--environment", "staging", "--service", "my-app"]
        stamp = deployment.run(parser.parse_args(common + ["build-capture", *labels, "--output", str(self.capture)]))
        self.assertEqual(stamp["snapshot"], inputs.inventory(self.src, ["src"]))
        self.assertEqual(stamp["capture_sha256"], sha(self.capture.read_bytes()))
        payload = b"static publication\x00\n"
        self.artifact.write_bytes(payload)
        result = deployment.run(parser.parse_args(common + [
            "deployment-bind", *labels, "--kind", "static-bundle", "--artifact", str(self.artifact),
            "--capture", str(self.capture), "--capture-sha256", stamp["capture_sha256"],
            "--deployed-digest", "sha256:" + sha(payload), "--output", str(self.output)]))
        wanted = {**self.labels, "deployment": sha(payload), "snapshot": stamp["snapshot"]}
        self.assertEqual(json.loads(self.output.read_bytes()), {"service_identity": wanted})
        self.assertEqual(result["service_identity"], wanted)
        self.assertEqual(result["identity_sha256"], sha(self.output.read_bytes()))
        self.assertNotIn(str(self.base), self.capture.read_text() + self.output.read_text())
        self.assertFalse((self.base / ".gargli").exists())

    def test_oci_manifest_and_multiarch_index_hash_original_wire_bytes(self):
        original = self.start()
        for index in (False, True):
            with self.subTest(index=index):
                data = raw_manifest(index=index)
                self.artifact.write_bytes(data)
                result = self.bind(original, kind="oci-manifest", output=self.base / f"oci-{index}.json")
                self.assertEqual(sha(data), result["service_identity"]["deployment"])
                reformatted = json.dumps(json.loads(data)).encode()
                self.assertNotEqual(sha(data), sha(reformatted))
                with self.assertRaisesRegex(ValueError, "delivered digest"):
                    self.bind(original, kind="oci-manifest", deployed_digest="sha256:" + sha(reformatted))
        self.assertFalse(self.output.exists())

    def test_wrong_artifact_or_tag_and_nonmanifest_rejected(self):
        original = self.start()
        bad_config = {"os": "linux", "architecture": "arm64"}
        for raw in [b"[]", json.dumps(bad_config).encode(), b'{"schemaVersion":2,"schemaVersion":2}',
                    b'{"schemaVersion":2,"mediaType":[]}', raw_manifest().replace(b"sha256:", b"not:")]:
            self.artifact.write_bytes(raw)
            with self.subTest(raw=raw[:20]), self.assertRaises(ValueError):
                self.bind(original, kind="oci-manifest")
        for label in ("latest", "sha256:" + "Z"*64, "sha256:" + "a"*64):
            with self.subTest(label=label), self.assertRaises(ValueError):
                self.bind(original, deployed_digest=label)
        self.assertFalse(self.output.exists())

    def test_capture_digest_and_release_destination_bindings(self):
        original = self.start()
        self.artifact.write_bytes(b"release")
        for change in ({"service": "other"}, {"environment": "prod"}, {"environment": "prod\nsecret"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.bind(original, **change)
        capture = json.loads(self.capture.read_bytes())
        capture["service"] = "other"
        self.capture.write_text(json.dumps(capture))
        with self.assertRaisesRegex(ValueError, "protected build job output"):
            self.bind(original, service="other")
        self.assertFalse(self.output.exists())

    def test_rejects_changed_target_bytes_mode_or_selection(self):
        original = self.start()
        self.artifact.write_bytes(b"release")
        self.product.write_text("changed")
        with self.assertRaisesRegex(ValueError, "source inventory"):
            self.bind(original)
        self.product.write_text("hello world")
        self.product.chmod(self.product.stat().st_mode ^ 0o100)
        with self.assertRaisesRegex(ValueError, "source inventory"):
            self.bind(original)
        for change in ({"target": ["src/page.txt"]}, {"task": "different"}):
            self.config.write_text(json.dumps({**self.settings, **change}))
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "task and target selection"):
                self.bind(original)
        self.assertFalse(self.output.exists())

    def test_different_delivery_digests_same_source_for_rolling_deployments(self):
        original = self.start()
        self.artifact.write_bytes(b"static artifact A")
        first = self.bind(original)
        self.artifact.write_bytes(b"static artifact B")
        second = self.bind(original, output=self.base / "next.json")
        self.assertNotEqual(first["service_identity"]["deployment"], second["service_identity"]["deployment"])
        self.assertEqual(first["service_identity"]["snapshot"], second["service_identity"]["snapshot"])
        self.assertEqual(json.loads(self.output.read_bytes())["service_identity"], first["service_identity"])

    def test_record_is_never_overwritten_even_by_concurrent_publishers(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            attempts = [pool.submit(self.start) for _ in range(4)]
        winners = [item.result() for item in attempts if item.exception() is None]
        self.assertEqual(len(winners), 1)
        self.assertEqual(winners[0]["capture_sha256"], sha(self.capture.read_bytes()))
        self.assertTrue(all(isinstance(item.exception(), FileExistsError) for item in attempts if item.exception()))
        self.artifact.write_bytes(b"payload")
        self.output.write_bytes(b"prior evidence")
        with self.assertRaises(FileExistsError):
            self.bind(winners[0])
        self.assertEqual(self.output.read_bytes(), b"prior evidence")
        self.assertFalse(any(self.base.glob(".gargli-record-*")))

    def test_rejects_unsafe_records_or_artifact_files(self):
        for path in [self.src / "src/out", self.src / "checks/out", self.base / ".gargli/out"]:
            with self.subTest(path=path.name), self.assertRaises((OSError, ValueError)):
                deployment.build_capture(self.config, **self.labels, output=path)
            self.assertFalse(path.exists())
        original = self.start()
        target = self.base / "real"
        target.write_bytes(b"artifact")
        self.artifact.symlink_to(target)
        with self.assertRaises((OSError, ValueError)):
            self.bind(original)
        self.artifact.unlink()
        os.mkfifo(self.artifact)
        with self.assertRaisesRegex(ValueError, "regular file"):
            deployment.deployment_bind(self.config, **self.labels, kind="static-bundle", artifact=self.artifact,
                                       capture=self.capture, capture_sha256=original["capture_sha256"],
                                       deployed_digest="sha256:" + "b"*64, output=self.output)
        self.assertFalse(self.output.exists())

    def test_size_limits_and_io_errors_do_not_leave_partial_identity(self):
        original = self.start()
        self.artifact.write_bytes(b"12345")
        with patch.object(deployment, "BUNDLE_LIMIT", 4), self.assertRaisesRegex(ValueError, "size limit"):
            self.bind(original)
        with patch.object(os, "fsync", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.bind(original)
        self.assertFalse(self.output.exists())
        self.assertFalse(any(self.base.glob(".gargli-record-*")))
        with patch.object(os, "fsync", side_effect=[None, OSError("disk error")]), self.assertRaisesRegex(
                OSError, "record was published"):
            self.bind(original)
        self.assertEqual(json.loads(self.output.read_bytes())["service_identity"]["snapshot"], original["snapshot"])
        with self.assertRaises(FileExistsError):
            self.bind(original)
