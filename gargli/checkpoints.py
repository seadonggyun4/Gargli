"""Store verified, content-addressed copies of the declared target files."""
import errno
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from . import inputs


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _validate(path, targets, expected):
    if path.is_symlink() or not path.is_dir() or inputs.inventory(path, targets) != expected:
        raise ValueError("checkpoint content does not match the inspected snapshot")


def capture(store, root, targets, expected):
    store.mkdir(mode=0o700, exist_ok=True)
    if store.is_symlink() or store.stat().st_uid != os.getuid() or store.stat().st_mode & 0o077:
        raise ValueError("checkpoint storage must be a private directory")
    final = store / expected
    if final.exists():
        _validate(final, targets, expected)
    else:
        with TemporaryDirectory(dir=store) as scratch:
            candidate = Path(scratch) / "snapshot"
            candidate.mkdir(mode=0o700)
            if inputs.inventory(root, targets, copy_to=candidate) != expected:
                raise ValueError("target changed while saving its checkpoint")
            _validate(candidate, targets, expected)
            for directory, _, _ in os.walk(candidate, topdown=False):
                _sync_directory(directory)
            try:
                os.rename(candidate, final)
            except OSError as exc:
                if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                    raise
                _validate(final, targets, expected)
    _sync_directory(store)
    _sync_directory(store.parent)
    return {"snapshot": expected, "targets": list(targets)}


def recover(store, checkpoint, destination):
    """Write only to a newly claimed directory. Retain partial output on an I/O failure."""
    expected = checkpoint["snapshot"]
    if not re.fullmatch(r"[0-9a-f]{64}", expected) or store.is_symlink():
        raise ValueError("invalid checkpoint location")
    targets = checkpoint["targets"]
    source = store / expected
    _validate(source, targets, expected)
    destination.mkdir(mode=0o700)
    try:
        if inputs.inventory(source, targets, copy_to=destination) != expected:
            raise ValueError("checkpoint changed during recovery")
        _validate(destination, targets, expected)
    except (ValueError, OSError) as exc:
        raise ValueError(f"recovery incomplete in {destination}: {exc}") from exc
