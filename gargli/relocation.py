"""Exact-byte relocation of an operator-selected native Node checker on POSIX."""
from contextlib import ExitStack, contextmanager
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

from . import inputs


class RelocationError(ValueError):
    issue = "CHECKER_CHANGE_REVIEW_REQUIRED"


class StagingError(RelocationError):
    issue = "CHECKER_STAGING_UNAVAILABLE"


def selection(task, contract, specs, frozen, original, replacement, sha256, reason):
    original, replacement = str(original), str(replacement)
    if (os.name != "posix" or not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", sha256)
            or not isinstance(reason, str) or not reason.strip() or len(reason) > 1024):
        raise RelocationError("Invalid executable relocation request")
    source = Path(original)
    dest = Path(replacement)
    if (not source.is_absolute() or not dest.is_absolute() or source.name != "node" or dest.name != "node"
            or source.anchor != "/" or dest.anchor != "/" or ".." in source.parts or ".." in dest.parts
            or str(source) != original or str(dest) != replacement or source == dest
            or source.is_relative_to(frozen["root"]) or dest.is_relative_to(frozen["root"])):
        raise RelocationError("Select two distinct absolute Node paths outside the project")
    affected = []
    for key, identity in frozen["programs"].items():
        if not identity or original not in identity[:2]:
            continue
        spec = specs[key]
        if (identity != [original, original, sha256] or spec["argv"][0] != original
                or spec["target_mode"] != "local-process" or spec["format"] != "cases-json"):
            raise RelocationError("Only a directly registered native Node local cases-json checker may move")
        affected.append(key)
    if not affected:
        raise RelocationError("No registered checker matches the selected executable")
    return {"task": task, "contract": contract, "original": original, "replacement": replacement,
            "sha256": sha256, "checkers": sorted(affected), "reason": reason}


def _secure_owner(info, *, directory):
    # A sticky root-owned tmp ancestor permits the owner to create a private directory.
    return (info.st_uid in (0, os.getuid())
            and (not info.st_mode & 0o022 or
                 directory and info.st_uid == 0 and info.st_mode & stat.S_ISVTX))


@contextmanager
def _trusted_directory(path):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open("/", flags)
    try:
        for name in path.parts[1:]:
            child = os.open(name, flags, dir_fd=directory)
            os.close(directory)
            directory = child
            if not _secure_owner(os.fstat(directory), directory=True):
                raise RelocationError("The replacement must use an operator-controlled directory")
        yield directory
    finally:
        os.close(directory)


@contextmanager
def _open_executable(path):
    with _trusted_directory(path.parent) as directory:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or not _secure_owner(info, directory=False)
                    or not os.access(path, os.X_OK) or not info.st_mode & 0o111
                    or info.st_mode & (stat.S_ISUID | stat.S_ISGID)):
                raise RelocationError("The replacement must be a regular operator-controlled executable")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                yield stream
        finally:
            os.close(fd)


def verify(record, destination=None):
    """Hash the open file; when launching, copy exactly those bytes into a private directory."""
    path = Path(record["replacement"])
    h = hashlib.sha256()
    try:
        with _open_executable(path) as stream:
            head = stream.peek(4)[:4]
            if head not in (b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf",
                            b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xce", b"\xca\xfe\xba\xbe",
                            b"\xbe\xba\xfe\xca", b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca"):
                raise RelocationError("The replacement must contain a native executable image")
            while chunk := stream.read(1024 * 1024):
                h.update(chunk)
                if destination is not None:
                    try:
                        destination.write(chunk)
                    except OSError as exc:
                        raise StagingError("Unable to copy the registered checker executable") from exc
    except OSError as exc:
        raise RelocationError("The selected executable cannot be safely opened") from exc
    if h.hexdigest() != record["sha256"]:
        raise RelocationError("The selected executable no longer matches the registered SHA-256")


@contextmanager
def staged(record, product_root):
    # Executing by pathname after hashing the selected file would allow a
    # concurrent replacement between verification and exec, even with O_NOFOLLOW.
    with ExitStack() as cleanup:
        try:
            parent = Path(tempfile.gettempdir()).resolve(strict=True)
            if parent.is_relative_to(product_root):
                raise StagingError("The checker staging directory must be outside the product")
            with _trusted_directory(parent):
                temp = cleanup.enter_context(tempfile.TemporaryDirectory(prefix="gargli-executable-", dir=parent))
            path = Path(temp) / "node"
            with path.open("xb") as stream:
                verify(record, stream)
            path.chmod(0o500)
        except OSError as exc:
            raise StagingError("Unable to stage the registered checker executable") from exc
        yield str(path)


def receipt(record):
    return {"review_sha256": inputs.digest(record), "replacement": record["replacement"],
            "sha256": record["sha256"]}
