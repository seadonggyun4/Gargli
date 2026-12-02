"""Build-pipeline integration for a trusted checkout and independently reported delivery digest.

Capture before the build, then bind only the raw artifact that was delivered.
Neither operation runs the build, contacts a registry, deploys or opens QA history.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import sys

from . import inputs
from .adapters import SERVICE_NAME, SHA256

CAPTURE_FORMAT = "gargli.build-capture/v1"
CAPTURE_LIMIT = 4096
MANIFEST_LIMIT = 4 * 1024**2
BUNDLE_LIMIT = 1024**3
MANIFEST_TYPES = {
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
}
INDEX_TYPES = {
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
}


def _identifier(value):
    if not isinstance(value, str) or not SERVICE_NAME.fullmatch(value):
        raise ValueError("service and environment must be bounded public identifiers")
    return value


def _sha256(value):
    if not isinstance(value, str) or not SHA256.fullmatch(value):
        raise ValueError("expected a lowercase SHA-256 digest")
    return value


def _selection(config):
    # The checkout may move between jobs and the checker binding is reviewed after release.
    return inputs.digest({"task": config["task"], "target": sorted(config["target"])})


def _canonical_output(output):
    path = Path(output).absolute()
    if ".." in path.parts:
        raise ValueError("use a canonical output path")
    # /tmp and /var are system aliases on macOS, including tempfile's defaults.
    if sys.platform == "darwin" and len(path.parts) > 1 and path.parts[1] in {"tmp", "var"}:
        system_path = Path("/private", path.parts[1])
        if Path("/", path.parts[1]).resolve() == system_path:
            path = system_path.joinpath(*path.parts[2:])
    if path.parent.resolve() != path.parent:
        raise ValueError("select an unlinked output directory")
    return path


def _output_location(output, root, config, config_path, area, state_path=None):
    """Accept designated project record locations and operator-selected ordinary directories."""
    path = _canonical_output(output)
    config_path = Path(config_path).resolve()
    state = Path(state_path).resolve() if state_path else config_path.parent / ".gargli" / "history.db"
    protected = {config_path, state, *(Path(str(state) + ext) for ext in ("-wal", "-shm", "-journal"))}
    if "preflight" in config:
        protected.add(config_path.parent / config["preflight"]["evidence_file"])
    roots = (root, config_path.parent)
    if ".gargli" in path.parts:
        if path.parts.count(".gargli") != 1 or not any(base / ".gargli" / area in path.parents for base in roots):
            raise ValueError("select the designated project record directory for this command")
    if (path in protected or any(part in {".git", ".golem"} or part.endswith(".checkpoints")
                                 for part in path.parts)
            or path.name.endswith(("-journal", "-wal", "-shm"))
            or any(path.is_relative_to(root / name) for name in config["target"] + config["baseline"])):
        raise ValueError("keep evidence outside the QA inputs, configuration and protected storage")
    return path


@contextmanager
def _output_directory(parent):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(parent.anchor, flags)
    try:
        previous = ""
        for part in parent.parts[1:]:
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if part != ".gargli" and not (previous == ".gargli" and part in {"builds", "deployments", "exports"}):
                    raise
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass  # Concurrent creators are checked by O_NOFOLLOW and O_DIRECTORY.
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            previous = part
        yield fd
    finally:
        os.close(fd)


def _publish(output, record):
    data = (json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()
    name = ".gargli-record-" + secrets.token_hex(16)
    with _output_directory(output.parent) as directory:
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            # Publish all bytes at once, refusing existing files and racing writers alike.
            os.link(name, output.name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        finally:
            os.unlink(name, dir_fd=directory)
        try:
            os.fsync(directory)
        except OSError as error:
            raise OSError("record was published but directory sync failed; inspect the existing record") from error
    return hashlib.sha256(data).hexdigest()


def _read_file(path, limit, *, collect):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    digest = hashlib.sha256()
    byte_count = 0
    data = bytearray()
    with os.fdopen(fd, "rb") as stream:
        start = os.fstat(stream.fileno())
        if not stat.S_ISREG(start.st_mode) or not 0 < start.st_size <= limit:
            raise ValueError("expected a nonempty regular file within the input size limit")
        for chunk in iter(lambda: stream.read(128 * 1024), b""):
            byte_count += len(chunk)
            if byte_count > limit:
                raise ValueError("build input exceeds its size limit")
            digest.update(chunk)
            if collect:
                data.extend(chunk)
        end = os.stat(path, follow_symlinks=False)
        if (not os.path.samestat(start, end) or byte_count != start.st_size or start.st_size != end.st_size
                or start.st_mtime_ns != end.st_mtime_ns or start.st_ctime_ns != end.st_ctime_ns):
            raise ValueError("build input changed during hashing")
    return digest.hexdigest(), data


def _json(data):
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=inputs._unique, parse_constant=inputs.invalid_constant)
    except (UnicodeError, ValueError, RecursionError) as error:
        raise ValueError("expected bounded, unambiguous JSON") from error


def _validate_manifest(data):
    # The delivery system supplies the trusted reference. Recognize the envelope so
    # an image config or inspect output cannot accidentally be used as the artifact.
    record = _json(data)
    if (not isinstance(record, dict) or type(record.get("schemaVersion")) is not int
            or record["schemaVersion"] != 2):
        raise ValueError("expected a raw OCI image manifest or index")
    media = record.get("mediaType")
    if isinstance(media, str) and media in MANIFEST_TYPES and isinstance(record.get("layers"), list):
        descriptors = [record.get("config"), *record["layers"]]
    elif isinstance(media, str) and media in INDEX_TYPES and isinstance(record.get("manifests"), list):
        descriptors = record["manifests"]
    else:
        raise ValueError("expected an OCI or Docker v2 image manifest/index with its media type")
    if not descriptors:
        raise ValueError("expected a deployable image descriptor")
    for descriptor in descriptors:
        if (not isinstance(descriptor, dict) or not isinstance(descriptor.get("digest"), str)
                or not descriptor["digest"].startswith("sha256:")
                or not SHA256.fullmatch(descriptor["digest"][7:])
                or type(descriptor.get("size")) is not int or descriptor["size"] < 0
                or not isinstance(descriptor.get("mediaType"), str) or not descriptor["mediaType"]):
            raise ValueError("expected valid SHA-256 image descriptors")


def build_capture(config_path, *, service, environment, output, state_path=None):
    """Fingerprint the selected build inputs using exactly the QA inventory algorithm."""
    config, root, _ = inputs.settings(config_path)
    location = _output_location(output, root, config, config_path, "builds", state_path)
    record = {"schema": CAPTURE_FORMAT, "service": _identifier(service), "environment": _identifier(environment),
              "selection": _selection(config), "snapshot": inputs.inventory(root, config["target"]),
              "captured_at": datetime.now(timezone.utc).isoformat()}
    signature = _publish(location, record)
    return {"capture_sha256": signature, "service": service, "environment": environment, "snapshot": record["snapshot"]}


def deployment_bind(config_path, *, service, environment, capture, capture_sha256, kind, artifact, deployed_digest, output,
                    state_path=None):
    """Publish the exact identity probe payload for the release-specific deployment sidecar."""
    config, root, _ = inputs.settings(config_path)
    location = _output_location(output, root, config, config_path, "deployments", state_path)
    expected = _sha256(capture_sha256)
    actual, data = _read_file(capture, CAPTURE_LIMIT, collect=True)
    if actual != expected:
        raise ValueError("capture digest differs from the protected build job output")
    stamp = _json(data)
    inputs.fields(stamp, ("schema", "service", "environment", "selection", "snapshot", "captured_at"))
    if stamp["schema"] != CAPTURE_FORMAT or stamp["selection"] != _selection(config):
        raise ValueError("capture does not describe this task and target selection")
    snapshot = _sha256(stamp["snapshot"])
    if (_identifier(service), _identifier(environment)) != (stamp["service"], stamp["environment"]):
        raise ValueError("build capture belongs to a different deployment service or environment")
    if kind not in ("oci-manifest", "static-bundle"):
        raise ValueError("select oci-manifest or static-bundle")
    if not isinstance(deployed_digest, str) or not deployed_digest.startswith("sha256:"):
        raise ValueError("supply the delivery system's immutable sha256:<digest>")
    expected_artifact = _sha256(deployed_digest[7:])
    image = kind == "oci-manifest"
    observed, manifest = _read_file(artifact, MANIFEST_LIMIT if image else BUNDLE_LIMIT, collect=image)
    if observed != expected_artifact:
        raise ValueError("artifact bytes differ from the delivered digest")
    if image:
        _validate_manifest(manifest)
    if inputs.inventory(root, config["target"]) != snapshot:
        raise ValueError("source inventory changed since build capture")
    identity = {"service": service, "environment": environment, "deployment": observed, "snapshot": snapshot}
    signature = _publish(location, {"service_identity": identity})
    return {"service_identity": identity, "kind": kind, "capture_sha256": actual, "identity_sha256": signature}


def export_run(config_path, state_path, run_id, *, output):
    """Copy a recorded run. No current verdict, deployment probe, or new reservation is produced."""
    from .history import History, HistoryError
    from .preflight import readonly_history_copy

    config, root, _ = inputs.settings(config_path)
    location = _output_location(output, root, config, config_path, "exports", state_path)
    with readonly_history_copy(Path(state_path).absolute()) as copied:
        run = History(copied, readonly=True).status(inputs.word(run_id))
        if run["lineage"] != config["task"]:
            raise HistoryError("UNKNOWN_RUN")
        record = {"schema": "gargli.run-export/v1", "observation_scope": "recorded_run_only",
                  "run_id": run["run_id"], "task": run["lineage"], "contract": run["contract_digest"],
                  "snapshot": run["input_digest"], "state": run["state"], "attempt": run["attempt"],
                  "started_at": run["started_at"], "finished_at": run["finished_at"],
                  "stop_reason": run["stop_reason"], "reserved_calls": run["calls"],
                  "reserved_seconds": run["seconds"], "result": run["result"]}
    fingerprint = _publish(location, record)
    return {"run_id": run["run_id"], "state": run["state"], "export_sha256": fingerprint}


def add_commands(commands):
    capture = commands.add_parser("build-capture", help="record the selected inputs at build time")
    capture.add_argument("--service", required=True)
    capture.add_argument("--environment", required=True)
    capture.add_argument("--output", type=Path, required=True, help="new capture file outside tracked inputs")
    bind = commands.add_parser("deployment-bind", help="bind a build capture to the delivered artifact digest")
    bind.add_argument("--service", required=True, help="public identifier of the delivery destination")
    bind.add_argument("--environment", required=True, help="environment of the delivery destination")
    bind.add_argument("--capture", type=Path, required=True)
    bind.add_argument("--capture-sha256", required=True, help="capture digest retained by the trusted build job")
    bind.add_argument("--kind", choices=("oci-manifest", "static-bundle"), required=True)
    bind.add_argument("--artifact", type=Path, required=True, help="raw manifest/index or exact static release bundle")
    bind.add_argument("--deployed-digest", required=True, help="independent delivery system digest, sha256:<hex>")
    bind.add_argument("--output", type=Path, required=True, help="new release-bound identity JSON")


def run(args):
    if args.action == "build-capture":
        return build_capture(args.config, service=args.service, environment=args.environment, output=args.output,
                             state_path=getattr(args, "state", None))
    if args.action == "deployment-bind":
        return deployment_bind(args.config, service=args.service, environment=args.environment, capture=args.capture,
                               capture_sha256=args.capture_sha256, kind=args.kind,
                               artifact=args.artifact, deployed_digest=args.deployed_digest, output=args.output,
                               state_path=getattr(args, "state", None))
    raise ValueError("unknown build command")
