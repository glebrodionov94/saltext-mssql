"""Keep SQL file outcomes in the minion's private local cache."""

import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path


def marker_path(cachedir, instance, database, name):
    root = Path(cachedir)
    if not root.is_absolute():
        raise ValueError("An absolute cachedir is required")
    key = json.dumps([instance.casefold(), database, name]).encode("ascii")
    return root / "win_mssql_script" / (hashlib.sha256(key).hexdigest() + ".marker")


@contextmanager
def locked(path, preview):
    """Use a stable sidecar; replacing the marker must not release the lock."""
    if preview:
        yield
        return
    path.parent.mkdir(mode=0o700, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as guard:
        guard.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _record(value):
    if not re.fullmatch(r"(applied|uncertain) [0-9a-f]{64}", value):
        raise ValueError("Invalid marker")
    status, digest = value.split()
    return {"status": status, "sha256": digest}


def current(path):
    try:
        with path.open(encoding="ascii") as stream:
            return _record(stream.read(76))
    except FileNotFoundError:
        return None


def read(path):
    marker = current(path)
    if marker is None:
        return None
    if marker["status"] != "applied":
        raise ValueError("Uncertain marker")
    return marker["sha256"]


def _publish(path, text):
    """Flush a complete record before publishing it on the same volume."""
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(text.encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


_LIMIT = 16


def transitions(path):
    """Return oldest first, or None if the auxiliary log is unreadable."""
    try:
        with path.with_suffix(".history").open(encoding="ascii") as stream:
            text = stream.read(76 * _LIMIT + 1)
        rows = text.split("\n")
        if len(rows) > _LIMIT:
            return None
        return [_record(row) for row in rows]
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        return None


def write(path, status, digest):
    """Publish the authoritative marker first, under the state's existing lock."""
    value = f"{status} {digest}"
    _publish(path, value)
    rows = transitions(path) or []
    lines = [f"{row['status']} {row['sha256']}" for row in rows]
    lines.append(value)
    try:
        _publish(path.with_suffix(".history"), "\n".join(lines[-_LIMIT:]))
    except OSError:
        pass  # Diagnostic history must never change execution or retry decisions.
