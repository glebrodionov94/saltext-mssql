"""Trusted file preflight and single-session execution, separate from marker SQL."""

import ctypes
import hashlib
import math
import os
import re
import stat
from contextlib import closing
from pathlib import Path, PureWindowsPath
from time import monotonic

from saltext.mssql.utils import _connection
from saltext.mssql.utils import _operation

_LIMIT = 8 * 1024 * 1024
_ENCODINGS = {"auto", "utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be"}


def _reserved(part):
    if hasattr(os.path, "isreserved"):
        return os.path.isreserved(part)
    return PureWindowsPath(part).is_reserved()


def _parts(name):
    if not name.lower().endswith(".sql"):
        raise ValueError
    for part in re.split(r"[/\\]", name):
        if (not part or part.endswith((".", " ")) or _reserved(part)
                or re.search(r'[<>:"|?*\x00-\x1f]', part)):
            raise ValueError


def _read(salt, source, saltenv):
    if source.startswith("salt://"):
        name = source[7:]
        if "\\" in name or "#" in name or "%" in name:
            raise ValueError
        _parts(name)
        source = salt["cp.cache_file"](source, saltenv=saltenv)
    if os.name != "nt" or not re.match(r"^[a-zA-Z]:[\\/]", source):
        raise ValueError
    _parts(source[3:])
    path = Path(source)
    if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3:
        raise ValueError
    for component in (*reversed(path.parents), path):
        info = component.lstat()
        if info.st_file_attributes & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_OFFLINE):
            raise ValueError
    if not stat.S_ISREG(info.st_mode) or info.st_size > _LIMIT:
        raise ValueError
    with path.open("rb") as stream:
        return stream.read(_LIMIT + 1)


def _decode(data, encoding):
    if encoding == "auto":
        encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    text = data.decode(encoding).removeprefix("\ufeff")
    if "\0" in text or "\ufffe" in text:
        raise ValueError
    return text


# Consume delimiters only in their own lexical context. In particular a pair
# of dashes inside a string cannot hide its closing quote.
_START = re.compile(r"--|/\*|['\"\[]")
_BLOCK = re.compile(r"/\*|\*/")
_END = {"[": "]", "'": "'", '"': '"'}
_GO = re.compile(r"go(?:\s+([0-9]+))?\s*(?:--.*)?", re.I)
_COMMAND = re.compile(r"(?:go\b|:|!!|(?:exit|quit)\b|(?:reset|list|ed)\s*(?:--.*)?\Z)", re.I)


def _scan(line, depth, quote):
    pos = 0
    code = False
    while pos < len(line):
        if quote:
            end = line.find(quote, pos)
            if end < 0:
                break
            pos = end + 1
            if line.startswith(quote, pos):
                pos += 1
            else:
                quote = None
        elif depth:
            marker = _BLOCK.search(line, pos)
            if not marker:
                break
            depth += 1 if marker[0] == "/*" else -1
            pos = marker.end()
        else:
            marker = _START.search(line, pos)
            if line[pos:marker.start() if marker else None].strip():
                code = True
            if not marker or marker[0] == "--":
                break
            pos = marker.end()
            if marker[0] == "/*":
                depth = 1
            else:
                code = True
                quote = _END[marker[0]]
    return depth, quote, code


def _batches(text):
    batches = []
    start = depth = 0
    quote = None
    active = False
    # Split only at SQL line endings, never at Unicode separators in literals.
    for match in re.finditer(r"[^\r\n]*(?:\r\n?|\n|\Z)", text):
        line = match[0].rstrip("\r\n")
        stripped = line.lstrip()
        if not depth and not quote and _COMMAND.match(stripped):
            go = _GO.fullmatch(stripped)
            if not go:
                raise ValueError
            repeat = int(go[1] or 1)
            if not 1 <= repeat <= 100 or (go[1] and not active):
                raise ValueError
            if active:
                batches.extend([text[start:match.start()]] * repeat)
                if len(batches) > 10000:
                    raise ValueError
            active = False
            start = match.end()
        else:
            depth, quote, code = _scan(line, depth, quote)
            active |= code
    if active:
        batches.append(text[start:])
    if depth or quote or not batches or len(batches) > 10000:
        raise ValueError
    return batches


def _remaining(start, timeout):
    seconds = timeout - math.floor(monotonic() - start)
    if seconds <= 0:
        raise TimeoutError
    return seconds


def run(salt, pillar, source, database, instance_name, saltenv, encoding, timeout,
        source_hash, confirm, test):
    """Return only fixed diagnostics and metadata, never file or provider text."""
    result = dict(sha256="", batches=0, batches_completed=0, phase="validate")
    message = "Invalid SQL file arguments."
    attempted = False

    def reject():
        return _operation.outcome("uncertain" if attempted else "failed", message,
                                  stage=result["phase"], code="file_" + result["phase"], **result)

    try:
        if (type(test) is not bool or type(confirm) is not bool
                or type(timeout) is not int or not 1 <= timeout <= 86400
                or not isinstance(database, str) or not database.strip()
                or len(database) > 128 or "\0" in database
                or not re.fullmatch(r"[A-Za-z0-9_$#]{1,16}", instance_name)
                or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", saltenv)):
            return reject()
        encoding = encoding.lower().replace("_", "-")
        if encoding not in _ENCODINGS:
            return reject()
        if not test and not confirm:
            message = "Execution requires confirm=True. Use test=True to preview."
            return reject()
        message = "Cannot read a trusted local SQL file (maximum 8 MiB)."
        data = _read(salt, source, saltenv)
        if len(data) > _LIMIT:
            return reject()
        result["sha256"] = hashlib.sha256(data).hexdigest()
        if source_hash is not None:
            message = "Invalid or mismatched source_hash."
            if not isinstance(source_hash, str) or source_hash.lower() != result["sha256"]:
                return reject()
        message = "Invalid SQL encoding, quoting, batch limit or unsupported directive."
        batches = _batches(_decode(data, encoding))
        result["batches"] = len(batches)
        action = {"file": {"action": "execute", "sha256": result["sha256"], "batches": len(batches)}}
        if test:
            result["phase"] = "preview"
            return _operation.outcome("planned", "SQL file parsed; no SQL executed.", action, **result)
        message = "SQL session could not be opened; no batches submitted."
        result["phase"] = "connect"
        start = monotonic()
        with closing(_connection.connect(instance_name, pillar, timeout, database)) as conn:
            for index, batch in enumerate(batches, 1):
                message = (
                    f"SQL file failed at batch {index}; partial execution possible. "
                    "Verify server state before retrying."
                )
                # pyodbc copies the statement timeout at cursor creation.
                conn.timeout = _remaining(start, timeout)
                with closing(conn.cursor()) as cursor:
                    result["phase"] = "execute"
                    attempted = True
                    cursor.execute(batch)
                    while cursor.nextset():
                        _remaining(start, timeout)
                    result["batches_completed"] = index
                    _remaining(start, timeout)
    except Exception:
        return reject()
    return _operation.outcome("applied", "SQL file executed successfully.", action, **result)
