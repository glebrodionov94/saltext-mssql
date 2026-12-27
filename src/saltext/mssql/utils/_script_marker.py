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


def read(path):
    try:
        value = path.read_text(encoding="ascii")
    except FileNotFoundError:
        return None
    if not re.fullmatch(r"applied [0-9a-f]{64}", value):
        raise ValueError("Uncertain or invalid marker")
    return value.split()[1]


def write(path, status, digest):
    """Flush a complete record before publishing it on the same volume."""
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(f"{status} {digest}".encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
