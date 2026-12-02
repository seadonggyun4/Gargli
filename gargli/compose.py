"""Bind a Docker save's verified image config to one running Compose service instance.

Only operator-supplied evidence files are opened. Raw daemon inspect records and
image configuration may contain secrets; never forward them or their parser errors.
"""
from datetime import datetime
import hashlib
import os
from pathlib import Path
import re
import stat
import tarfile
import zlib

from . import deployment, inputs
from .adapters import COMPOSE_IMAGE_KIND, SHA256


FORMAT = "gargli.compose-binding/v1"
ARCHIVE_LIMIT = 8 * 1024**3
UNPACKED_LIMIT = 8 * 1024**3
JSON_LIMIT = 4 * 1024**2
RECORD_LIMIT = 32 * 1024
BLOCK = 128 * 1024
PLATFORM = re.compile(r"[a-z0-9][a-z0-9_.-]{0,31}/[a-z0-9][a-z0-9_.-]{0,31}(?:/[a-z0-9][a-z0-9_.-]{0,31})?")
STARTED = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?Z")


def _json(data):
    try:
        return deployment._json(data)
    except (ValueError, TypeError) as error:
        raise ValueError("invalid JSON evidence") from error


def _hex_digest(value):
    if not isinstance(value, str) or not value.startswith("sha256:"):
        raise ValueError("expected a Docker sha256 digest")
    return deployment._sha256(value[7:])


def _platform(value):
    if not isinstance(value, str) or not PLATFORM.fullmatch(value):
        raise ValueError("select an exact os/architecture[/variant] platform")
    return value


def _image_metadata(record, *, inspect):
    if not isinstance(record, dict):
        raise ValueError("expected image configuration evidence")
    keys = ("Os", "Architecture", "Variant") if inspect else ("os", "architecture", "variant")
    os_name, arch = record.get(keys[0]), record.get(keys[1])
    variant = record.get(keys[2], "")
    if not all(isinstance(part, str) and "/" not in part for part in (os_name, arch, variant)):
        raise ValueError("invalid Docker platform metadata")
    platform = _platform("/".join([os_name, arch] + ([variant] if variant else [])))
    rootfs = record.get("RootFS" if inspect else "rootfs")
    if not isinstance(rootfs, dict) or rootfs.get("Type" if inspect else "type") != "layers":
        raise ValueError("missing layer filesystem evidence")
    layers = rootfs.get("Layers" if inspect else "diff_ids")
    if not isinstance(layers, list) or len(layers) > 128:
        raise ValueError("expected up to 128 ordered layer DiffIDs")
    return platform, [_hex_digest(value) for value in layers]


def _members(stream, total):
    """Scan bounded headers of an uncompressed Docker save. Never extract paths or unpack pax data."""
    members = {}
    for _ in range(8193):
        header = stream.read(512)
        if len(header) != 512:
            raise ValueError("short Docker archive")
        if header == bytes(512):
            remaining = total - stream.tell()
            if remaining < 512 or remaining % 512:
                raise ValueError("incomplete Docker archive terminator")
            while data := stream.read(BLOCK):
                if any(data):
                    raise ValueError("unexpected data after Docker archive")
            return members
        try:
            member = tarfile.TarInfo.frombuf(header, "utf-8", "strict")
        except (tarfile.HeaderError, ValueError) as error:
            raise ValueError("invalid Docker archive header") from error
        if member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE):
            raise ValueError("Docker save contains an unsupported entry type")
        if member.name.startswith("/"):
            raise ValueError("absolute Docker archive member")
        directory = member.isdir()
        name = member.name.removeprefix("./").rstrip("/") if directory else member.name.removeprefix("./")
        if directory and name in ("", "."):
            if member.size:
                raise ValueError("directory entry has data")
            continue
        if (not name or any(part in ("", ".", "..") for part in name.split("/"))
                or "\\" in name or name in members):
            raise ValueError("unsafe or ambiguous Docker archive entry")
        offset = stream.tell()
        end = offset + (member.size + 511) // 512 * 512
        if member.size < 0 or end > total or (directory and member.size):
            raise ValueError("invalid Docker archive member size")
        members[name] = None if directory else (offset, member.size)
        stream.seek(end)
    raise ValueError("too many Docker archive entries")


def _member(members, name):
    entry = members.get(name) if isinstance(name, str) else None
    if not entry:
        raise ValueError("missing regular Docker archive member")
    return entry


def _small(stream, entry):
    offset, size = entry
    if not 0 < size <= JSON_LIMIT:
        raise ValueError("Docker metadata exceeds its size limit")
    stream.seek(offset)
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("incomplete Docker metadata")
    return data


def _layer(stream, entry, name, diff_id, budget):
    offset, size = entry
    stream.seek(offset)
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS) if stream.read(2) == b"\x1f\x8b" else None
    stream.seek(offset)
    encoded, decoded = hashlib.sha256(), hashlib.sha256()
    head = bytearray()
    consumed = 0

    def observe(chunk):
        nonlocal consumed
        consumed += len(chunk)
        if consumed > budget:
            raise ValueError("Docker layer expansion exceeds its size limit")
        decoded.update(chunk)
        head.extend(chunk[:512 - len(head)])

    remaining = size
    while remaining:
        block = stream.read(min(remaining, BLOCK))
        if not block:
            raise ValueError("incomplete Docker layer")
        remaining -= len(block)
        encoded.update(block)
        if decoder is None:
            observe(block)
        else:
            try:
                while block:
                    observe(decoder.decompress(block, BLOCK))
                    if decoder.unused_data:
                        raise ValueError("trailing data in compressed Docker layer")
                    block = decoder.unconsumed_tail
            except zlib.error as error:
                raise ValueError("invalid gzip Docker layer") from error
    if decoder and not decoder.eof:
        raise ValueError("incomplete gzip Docker layer")
    if len(head) != 512 or consumed % 512:
        raise ValueError("expected a plain or gzip-compressed tar layer")
    if any(head):
        try:
            tarfile.TarInfo.frombuf(head, "utf-8", "surrogateescape")
        except (tarfile.HeaderError, ValueError) as error:
            raise ValueError("unsupported Docker layer encoding") from error
    if name.startswith("blobs/sha256/") and name != "blobs/sha256/" + encoded.hexdigest():
        raise ValueError("Docker blob digest differs from its bytes")
    if decoded.hexdigest() != diff_id:
        raise ValueError("uncompressed layer differs from its declared DiffID")
    return consumed


def _archive(path, iid):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        begin = os.fstat(stream.fileno())
        if not stat.S_ISREG(begin.st_mode) or not 0 < begin.st_size <= ARCHIVE_LIMIT:
            raise ValueError("expected a bounded regular Docker save tar")
        members = _members(stream, begin.st_size)
        saved = _json(_small(stream, _member(members, "manifest.json")))
        if not isinstance(saved, list) or len(saved) != 1 or not isinstance(saved[0], dict):
            raise ValueError("select a Docker save with one image manifest")
        config_name, layers = saved[0].get("Config"), saved[0].get("Layers")
        if config_name not in (iid + ".json", "blobs/sha256/" + iid):
            raise ValueError("Docker archive config path differs from the build IID")
        data = _small(stream, _member(members, config_name))
        if hashlib.sha256(data).hexdigest() != iid:
            raise ValueError("raw Docker config bytes differ from the build IID")
        platform, diffs = _image_metadata(_json(data), inspect=False)
        if not isinstance(layers, list) or len(layers) != len(diffs):
            raise ValueError("Docker save layers differ from the config's ordered DiffIDs")
        budget = UNPACKED_LIMIT
        for name, diff_id in zip(layers, diffs):
            budget -= _layer(stream, _member(members, name), name, diff_id, budget)
        end = os.stat(path, follow_symlinks=False)
        if (not os.path.samestat(begin, end) or begin.st_size != end.st_size or begin.st_mtime_ns != end.st_mtime_ns
                or begin.st_ctime_ns != end.st_ctime_ns):
            raise ValueError("Docker save changed during verification")
    return platform, diffs


def _single_inspect(path):
    _, data = deployment._read_file(path, JSON_LIMIT, collect=True)
    records = _json(data)
    if not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict):
        raise ValueError("provide an inspect array containing exactly one object")
    return records[0]


def _instance(record, project, service):
    identifier = deployment._sha256(record.get("Id"))
    config = record.get("Config")
    labels = config.get("Labels") if isinstance(config, dict) else None
    if (not isinstance(labels, dict) or labels.get("com.docker.compose.project") != project
            or labels.get("com.docker.compose.service") != service
            or labels.get("com.docker.compose.oneoff", "False") not in ("False", "false")):
        raise ValueError("container is outside the selected Compose project/service")
    state = record.get("State")
    if (not isinstance(state, dict) or state.get("Status") != "running" or state.get("Running") is not True
            or any(state.get(k) is not False for k in ("Paused", "Restarting", "Dead"))):
        raise ValueError("a settled running Compose container is required")
    restarts = record.get("RestartCount")
    stamp = state.get("StartedAt")
    match = STARTED.fullmatch(stamp) if isinstance(stamp, str) else None
    if not match or int(match[1][:4]) <= 1 or type(restarts) is not int or not 0 <= restarts < 2**31:
        raise ValueError("incomplete container start or restart identity")
    try:
        datetime.fromisoformat(match[1])
    except ValueError:
        raise ValueError("invalid container start time") from None
    stamp = match[1] + "." + (match[2] or "").ljust(9, "0") + "Z"
    return inputs.digest([identifier, stamp, restarts])


def _inspect(image_inspect, container_inspect, project, service, platform):
    image = _single_inspect(image_inspect)
    container = _single_inspect(container_inspect)
    iid = _hex_digest(image.get("Id"))
    observed_platform, diffs = _image_metadata(image, inspect=True)
    if _hex_digest(container.get("Image")) != iid or observed_platform != platform:
        raise ValueError("container, inspected image and selected platform do not agree")
    return iid, diffs, _instance(container, project, service)


def bind(args):
    config, root, _ = inputs.settings(args.config)
    dest = deployment._output_location(args.output, root, config, args.config, "deployments", args.state)
    pin, data = deployment._read_file(args.capture, deployment.CAPTURE_LIMIT, collect=True)
    if pin != deployment._sha256(args.capture_sha256):
        raise ValueError("capture differs from its protected build-job digest")
    stamp = _json(data)
    inputs.fields(stamp, ("schema", "service", "environment", "selection", "snapshot", "captured_at"))
    service, environment = deployment._identifier(args.service), deployment._identifier(args.environment)
    if (stamp["schema"] != deployment.CAPTURE_FORMAT or stamp["selection"] != deployment._selection(config)
            or (stamp["service"], stamp["environment"]) != (service, environment)):
        raise ValueError("build capture belongs to a different selection or deployment")
    _, raw_iid = deployment._read_file(args.iidfile, 128, collect=True)
    iid = _hex_digest(raw_iid.decode("ascii").removesuffix("\n"))
    platform = _platform(args.platform)
    project, compose_service = deployment._identifier(args.compose_project), deployment._identifier(args.compose_service)
    packed_platform, diffs = _archive(args.artifact, iid)
    observed_iid, observed_diffs, instance = _inspect(args.image_inspect, args.container_inspect,
                                                      project, compose_service, platform)
    if (packed_platform, iid, diffs) != (platform, observed_iid, observed_diffs):
        raise ValueError("saved image, build IID and deploying daemon disagree")
    snapshot = deployment._sha256(stamp["snapshot"])
    if inputs.inventory(root, config["target"]) != snapshot:
        raise ValueError("source inventory changed since build capture")
    identity = {"service": service, "environment": environment, "deployment_kind": COMPOSE_IMAGE_KIND,
                "deployment": iid, "snapshot": snapshot, "instance": instance}
    record = {"schema": FORMAT, "capture_sha256": pin, "compose_project": project, "compose_service": compose_service,
              "platform": platform, "diff_ids": diffs, "service_identity": identity}
    return {"binding_sha256": deployment._publish(dest, record), "service_identity": identity}


def observe(args):
    digest, data = deployment._read_file(args.binding, RECORD_LIMIT, collect=True)
    if digest != deployment._sha256(args.binding_sha256):
        raise ValueError("compose binding differs from its reviewed digest")
    record = _json(data)
    inputs.fields(record, ("schema", "capture_sha256", "compose_project", "compose_service",
                          "platform", "diff_ids", "service_identity"))
    if record["schema"] != FORMAT:
        raise ValueError("unknown Compose binding format")
    pinned = record["service_identity"]
    inputs.fields(pinned, ("service", "environment", "deployment_kind", "deployment", "snapshot", "instance"))
    if pinned["deployment_kind"] != COMPOSE_IMAGE_KIND:
        raise ValueError("incorrect deployment kind for Compose")
    for key in ("deployment", "snapshot", "instance"):
        deployment._sha256(pinned[key])
    iid, diffs, instance = _inspect(args.image_inspect, args.container_inspect,
                                     deployment._identifier(record["compose_project"]),
                                     deployment._identifier(record["compose_service"]), _platform(record["platform"]))
    observed = {"deployment_kind": COMPOSE_IMAGE_KIND, "service": deployment._identifier(pinned["service"]),
                "environment": deployment._identifier(pinned["environment"]), "deployment": iid, "instance": instance}
    if iid != pinned["deployment"]:
        if instance == pinned["instance"]:
            raise ValueError("one running container instance cannot change its image config")
        return {"service_observation": observed}
    if diffs != record["diff_ids"]:
        raise ValueError("daemon layer evidence disagrees with the reviewed config")
    return {"service_identity": {**observed, "snapshot": pinned["snapshot"]}}


def add_commands(commands):
    bind_cmd = commands.add_parser("compose-bind", help="verify a Docker save and one running Compose container")
    for option in ("service", "environment", "capture-sha256", "platform", "compose-project", "compose-service"):
        bind_cmd.add_argument("--" + option, required=True)
    for option in ("capture", "artifact", "iidfile", "output"):
        bind_cmd.add_argument("--" + option, required=True, type=Path)
    obs = commands.add_parser("compose-observe", help="project fresh daemon evidence onto a reviewed binding")
    obs.add_argument("--binding", required=True, type=Path)
    obs.add_argument("--binding-sha256", required=True)
    for command in (bind_cmd, obs):
        command.add_argument("--image-inspect", required=True, type=Path)
        command.add_argument("--container-inspect", required=True, type=Path)


def run(args):
    if args.action == "compose-bind":
        return bind(args)
    if args.action == "compose-observe":
        return observe(args)
    raise ValueError("unknown Compose integration command")
