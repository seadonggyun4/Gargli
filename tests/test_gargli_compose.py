"""Verify single-platform Docker save and inspect inputs without touching an actual daemon."""
import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gargli import compose, deployment, inputs


def sha(value):
    return hashlib.sha256(value).hexdigest()


def encode(value):
    return json.dumps(value, separators=(",", ":")).encode()


def archive(entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, data in entries:
            member = tarfile.TarInfo(name)
            if isinstance(data, tuple):
                member.type, member.linkname = data
                tar.addfile(member)
            else:
                member.size = len(data)
                tar.addfile(member, io.BytesIO(data))
    return buf.getvalue()


class ComposeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve()
        self.config = self.repo / "gargli.json"
        (self.repo / "src").mkdir()
        (self.repo / "src/main").write_text("actual build input")
        (self.repo / "checks").mkdir()
        self.config.write_bytes(encode({"task": "compose", "root": ".", "target": ["src"], "baseline": ["checks"],
                                        "environment": "ci", "checkers": {}}))
        self.capture = self.repo / "capture.json"
        self.start = deployment.build_capture(self.config, service="api", environment="ci", output=self.capture)
        self.artifact = self.repo / "docker-save.tar"
        self.iidfile = self.repo / "image.iid"
        self.image_path = self.repo / "image.json"
        self.container_path = self.repo / "container.json"
        self.out = self.repo / "bound.json"
        self.layer = archive([("app.txt", b"sample")])
        self.diff = sha(self.layer)
        self.config_bytes = encode({"os": "linux", "architecture": "amd64",
                                    "rootfs": {"type": "layers", "diff_ids": ["sha256:" + self.diff]},
                                    "config": {"Env": ["DONT_ECHO=private-value"]}})
        self.iid = sha(self.config_bytes)
        self.iidfile.write_text("sha256:" + self.iid + "\n")
        self.image = {"Id": "sha256:" + self.iid, "Os": "linux", "Architecture": "amd64",
                      "RootFS": {"Type": "layers", "Layers": ["sha256:" + self.diff]}, "RepoTags": ["untrusted:latest"],
                      "Config": {"Env": ["DO_NOT_EXPORT=image-secret"]}}
        self.container = {"Id": "1" * 64, "Image": "sha256:" + self.iid, "RestartCount": 2,
                          "State": {"Running": True, "Status": "running", "Paused": False, "Dead": False,
                                    "Restarting": False, "StartedAt": "2026-12-02T01:02:03.4Z"},
                          "Config": {"Env": ["DO_NOT_EXPORT=container-secret"], "Image": "not-a-verified-tag:latest",
                                     "Labels": {"com.docker.compose.project": "sample",
                                                "com.docker.compose.service": "web"}}}
        self.write_inspect()
        self.artifact.write_bytes(archive(self.files()))

    def write_inspect(self):
        self.image_path.write_bytes(encode([self.image]))
        self.container_path.write_bytes(encode([self.container]))

    def files(self, *, modern=False, encoded_layer=None, layer_path=None, image_config=None):
        layer = (gzip.compress(self.layer, mtime=0) if modern else self.layer) if encoded_layer is None else encoded_layer
        config_name = "blobs/sha256/" + self.iid if modern else self.iid + ".json"
        layer_name = layer_path or ("blobs/sha256/" + sha(layer) if modern else self.diff + "/layer.tar")
        manifest = [{"Config": config_name, "Layers": [layer_name], "RepoTags": ["untrusted:latest"]}]
        return [("manifest.json", encode(manifest)), (config_name, image_config or self.config_bytes), (layer_name, layer)]

    def bind(self, **changes):
        options = dict(action="compose-bind", config=self.config, state=None, capture=self.capture,
                       capture_sha256=self.start["capture_sha256"], artifact=self.artifact,
                       iidfile=self.iidfile, platform="linux/amd64", compose_project="sample", compose_service="web",
                       image_inspect=self.image_path, container_inspect=self.container_path, service="api",
                       environment="ci", output=self.out)
        return compose.run(argparse.Namespace(**{**options, **changes}))

    def observe(self, signature):
        return compose.run(argparse.Namespace(action="compose-observe", binding=self.out,
                           binding_sha256=signature, image_inspect=self.image_path, container_inspect=self.container_path))

    def test_classic_and_oci_archive_produce_typed_filtered_attestations(self):
        before = self.bind()
        self.assertEqual(before["binding_sha256"], sha(self.out.read_bytes()))
        identity = before["service_identity"]
        self.assertEqual(identity, {"service": "api", "environment": "ci", "snapshot": self.start["snapshot"],
                                    "deployment": self.iid, "deployment_kind": "docker-compose-image-config",
                                    "instance": inputs.digest(["1"*64, "2026-12-02T01:02:03.400000000Z", 2])})
        self.assertEqual(self.observe(before["binding_sha256"]), {"service_identity": identity})
        self.artifact.write_bytes(archive(self.files(modern=True)))
        second = self.bind(output=self.repo / "again.json")
        self.assertEqual(before, second)
        for leak in ["private-value", "image-secret", "container-secret", "latest", str(self.repo),
                     self.container["Id"], "StartedAt", "Config.Env"]:
            self.assertNotIn(leak, self.out.read_text() + json.dumps(before))
        self.assertFalse((self.repo / ".gargli").exists())

    def test_restart_count_time_and_container_replace_change_observed_instance(self):
        original = self.bind()
        current = original["service_identity"]
        for key, value in [("RestartCount", 3), ("StartedAt", "2026-12-02T01:02:03.400000001Z"), ("Id", "2"*64)]:
            data = self.container["State"] if key == "StartedAt" else self.container
            old = data[key]
            data[key] = value
            self.write_inspect()
            with self.subTest(key=key):
                observed = self.observe(original["binding_sha256"])["service_identity"]
                self.assertNotEqual(observed["instance"], current["instance"])
                self.assertEqual({**observed, "instance": current["instance"]}, current)
            data[key] = old
        self.assertEqual(self.out.read_bytes()[-1:], b"\n")

    def test_observed_new_image_supplies_only_negative_evidence(self):
        original = self.bind()
        self.image["Id"] = "sha256:" + "a"*64
        self.container["Image"] = self.image["Id"]
        self.write_inspect()
        with self.assertRaisesRegex(ValueError, "cannot change its image"):
            self.observe(original["binding_sha256"])
        self.container["Id"] = "3"*64
        self.write_inspect()
        observation = self.observe(original["binding_sha256"])
        self.assertEqual(set(observation), {"service_observation"})
        self.assertEqual(set(observation["service_observation"]), {"service", "environment", "deployment_kind",
                                                                   "deployment", "instance"})
        self.assertEqual(observation["service_observation"]["deployment"], "a"*64)
        self.assertNotIn("snapshot", str(observation))

    def test_archive_checks_uncompressed_and_encoded_layer_digests(self):
        entries = [self.files(encoded_layer=archive([("other", b"layer")])),
                   self.files(modern=True, layer_path="blobs/sha256/" + "0"*64),
                   self.files(modern=True, encoded_layer=gzip.compress(self.layer)[:-8]),
                   self.files(modern=True, encoded_layer=gzip.compress(self.layer) + b"tail"),
                   self.files(encoded_layer=b"\x28\xb5\x2f\xfd" + bytes(508)),
                   self.files(image_config=self.config_bytes + b" ")]
        for index, files in enumerate(entries):
            with self.subTest(index=index):
                self.artifact.write_bytes(archive(files))
                with self.assertRaises(ValueError):
                    self.bind()
                self.assertFalse(self.out.exists())
        self.artifact.write_bytes(archive(self.files(modern=True)))
        with patch.object(compose, "UNPACKED_LIMIT", len(self.layer)-1), self.assertRaisesRegex(ValueError, "expansion"):
            self.bind()

    def test_rejects_ambiguous_unsafe_or_truncated_save_without_extraction(self):
        files = self.files()
        multiple = [("manifest.json", encode(json.loads(files[0][1]) * 2)), *files[1:]]
        for blob in [archive(files + [files[0]]), archive(files + [("../outside", b"x")]),
                     archive(files + [("link", (tarfile.SYMTYPE, "/somewhere"))]),
                     archive(files)[0:530], archive(multiple), archive(files) + archive(files)]:
            self.artifact.write_bytes(blob)
            with self.assertRaises(ValueError):
                self.bind()
            self.assertFalse(self.out.exists())
        self.assertFalse((self.repo / "link").exists())

    def test_inspect_platform_context_and_labels_must_match(self):
        for location, values in [
            (self.image, {"Os": "windows", "Architecture": "arm64", "Variant": "v8", "Id": "sha256:"+"e"*64}),
            (self.image["RootFS"], {"Layers": [], "Type": "other"}),
            (self.container, {"Image": "mutable:tag", "Id": "short", "RestartCount": True}),
            (self.container["Config"]["Labels"], {"com.docker.compose.project": "wrong",
                                                  "com.docker.compose.service": "wrong",
                                                  "com.docker.compose.oneoff": "True"}),
            (self.container["State"], {"Running": False, "Dead": True, "Paused": True, "Restarting": True,
                                      "Status": "exited", "StartedAt": "0001-01-01T00:00:00Z"}),
        ]:
            for key, new in values.items():
                old = location.copy()
                location[key] = new
                self.write_inspect()
                with self.subTest(key=key), self.assertRaises(ValueError):
                    self.bind()
                location.clear()
                location.update(old)
        self.assertFalse(self.out.exists())

    def test_multiple_containers_even_same_labels_and_inconsistent_inspects_are_unverified(self):
        original = self.bind()
        self.container_path.write_bytes(encode([self.container, {**self.container, "Id": "2"*64}]))
        with self.assertRaisesRegex(ValueError, "exactly one object"):
            self.observe(original["binding_sha256"])
        self.write_inspect()
        self.image_path.write_bytes(encode([self.image, self.image]))
        with self.assertRaisesRegex(ValueError, "exactly one object"):
            self.observe(original["binding_sha256"])
        self.image["Id"] = "sha256:" + "a"*64
        self.write_inspect()
        with self.assertRaisesRegex(ValueError, "do not agree"):
            self.observe(original["binding_sha256"])

    def test_changed_source_wrong_capture_iid_or_binding_are_refused(self):
        with self.assertRaises(ValueError):
            self.bind(capture_sha256="0"*64)
        with self.assertRaises(ValueError):
            self.bind(environment="prod")
        original = self.bind()
        with self.assertRaises(FileExistsError):
            self.bind()
        with self.assertRaises(ValueError):
            self.observe("0"*64)
        next_out = self.repo / "new.json"
        (self.repo / "src/main").write_text("edited")
        with self.assertRaisesRegex(ValueError, "source inventory"):
            self.bind(output=next_out)
        self.iidfile.write_text("sha256:" + sha(self.artifact.read_bytes()))
        with self.assertRaisesRegex(ValueError, "build IID"):
            self.bind(output=next_out)
        self.assertEqual(original["binding_sha256"], sha(self.out.read_bytes()))
        self.assertFalse(next_out.exists())
