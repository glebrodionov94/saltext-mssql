"""Private guards and reconciliation for win_mssql_script."""

import ctypes
import hashlib
import os
import re
import stat
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path

from saltext.mssql.utils import _operation
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._query import _PROOF, failure


_NAME = r"[a-z_][a-z0-9_]{0,127}"
_TABLE = rf"(?P<table>{_NAME}\.{_NAME})"
_EQ = rf"{_NAME}\s*=\s*\?"
_FILTER = rf"where\s+{_EQ}(?:\s+and\s+{_EQ})*"
_READ = rf"select\s+count\(\*\)\s+as\s+value\s+from\s+{_TABLE}(?:\s+{_FILTER})?"
_INSERT = (rf"insert\s+into\s+{_TABLE}\s*\(\s*(?P<cols>{_NAME}(?:\s*,\s*{_NAME})*)\s*\)"
           r"\s*values\s*\(\s*\?(?:\s*,\s*\?)*\s*\)")
_UPDATE = rf"update\s+top\s+\(1\)\s+{_TABLE}\s+set\s+{_EQ}\s+where\s+{_EQ}"
_LIMIT = 65536


def _target(instance, database, timeout, statement_timeout):
    if (not isinstance(instance, str) or not re.fullmatch(r"[A-Za-z0-9_$#]{1,16}", instance)
            or not isinstance(database, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", database)
            or database.lower() in ("master", "tempdb", "model", "msdb")):
        raise ValueError
    for seconds in (timeout, statement_timeout):
        if type(seconds) is not int or not 1 <= seconds <= 86400:
            raise ValueError
    return dict(instance_name=instance, database=database, timeout=timeout,
                statement_timeout=statement_timeout)


def _engine(salt, instance):
    info = salt["win_mssql.server_info"](instance_name=instance)
    server = info["server"]
    if (info.get("result") is not True or type(server["engine_edition"]) is not int
            or server["engine_edition"] not in (2, 3, 4)
            or not re.fullmatch(r"1[4-7](?:\.[0-9]+){2,3}", server["product_version"])):
        raise ValueError


def _source(source):
    if not isinstance(source, Mapping):
        return source
    if set(source) != {"path", "sha256"} or os.name != "nt":
        raise ValueError
    path, digest = source["path"], source["sha256"]
    if not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
        raise ValueError
    if (not isinstance(path, str) or not re.match(r"^[a-zA-Z]:[\\/]", path)
            or len(path.encode("utf-16le")) >= 520 or not path.lower().endswith(".sql")):
        raise ValueError
    for part in re.split(r"[\\/]", path[3:]):
        if (not part or part.endswith((".", " ")) or re.search(r'[<>:"|?*\x00-\x1f]', part)
                or re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]",
                                part.split(".")[0].rstrip(), flags=re.I)):
            raise ValueError
    target = Path(path)
    if ctypes.windll.kernel32.GetDriveTypeW(target.anchor) != 3:
        raise ValueError
    # Require administrator-controlled directories. Pin the exact bytes used
    # for the whole operation rather than reopening a validated path on apply.
    for component in (*reversed(target.parents), target):
        info = component.lstat()
        if info.st_file_attributes & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_OFFLINE):
            raise ValueError
        if component != target and not stat.S_ISDIR(info.st_mode):
            raise ValueError
    if not stat.S_ISREG(info.st_mode) or info.st_size > _LIMIT:
        raise ValueError
    with target.open("rb") as stream:
        data = stream.read(_LIMIT + 1)
    if len(data) > _LIMIT or hashlib.sha256(data).hexdigest() != digest.lower():
        raise ValueError
    return data.decode("utf-8-sig")


def _prepare(source, params, *, write=False):
    statement = _source(source)
    if not isinstance(statement, str) or len(statement) > _LIMIT:
        raise ValueError
    if params is None:
        params = ()
    if (not isinstance(params, (list, tuple)) or len(params) > 32
            or statement.count("?") != len(params)):
        raise ValueError
    for value in params:
        if type(value) is int and -(2**63) <= value < 2**63:
            continue
        if (not isinstance(value, str) or len(value) > 4000 or "\0" in value
                or len(value.encode("utf-16le")) > 8000):
            raise ValueError
    if not statement.isascii():
        raise ValueError
    # Match the ASCII grammar; str.strip() also discards U+001C through U+001F.
    whitespace = " \t\r\n\v\f"
    text = statement.strip(whitespace).removesuffix(";").rstrip(whitespace)
    match = re.fullmatch(_INSERT if write else _READ, text, re.I | re.ASCII)
    if write and not match:
        match = re.fullmatch(_UPDATE, text, re.I | re.ASCII)
    if not match:
        raise ValueError
    if "cols" in match.groupdict():
        columns = [s.strip() for s in match["cols"].split(",")]
    else:
        columns = re.findall(rf"({_NAME})\s*=", text, re.I | re.ASCII)
    if len({c.lower() for c in columns}) != len(params) or len(columns) != len(params):
        raise ValueError
    return statement, tuple(params), (match["table"], columns)


def _count(salt, target, statement, params):
    report = salt["win_mssql.query"](statement=statement, parameters=params, **target)
    if (report.get("result") is not True or not isinstance(report["columns"], list)
            or not isinstance(report["rows"], list)):
        raise ValueError
    (column,) = report["columns"]
    (row,) = report["rows"]
    if (type(column) is not str or column.lower() != "value"
            or not isinstance(row, Mapping) or set(row) != {column}):
        raise ValueError
    value = row[column]
    if type(value) is not int or value < 0:
        raise ValueError
    return value


def run(salt, operation, instance, database, timeout, statement_timeout, read, params,
        write=None, values=None, test=True, confirm=False, pillar=None):
    def reject(code, message):
        if operation != "apply":
            return failure(code, message)
        stage = "validate" if code == "InvalidInput" else "read"
        return _operation.outcome("failed", message, code=code, stage=stage, phase=stage)

    try:
        target = _target(instance, database, timeout, statement_timeout)
        if type(test) is not bool or type(confirm) is not bool or (not test and not confirm):
            return reject("InvalidInput", "Writes require test=False and confirm=True.")
        read, params, marker = _prepare(read, params)
        if operation == "apply":
            write, values, destination = _prepare(write, values, write=True)
            if not params or marker != destination or params != values:
                raise ValueError
    except Exception:
        return reject("InvalidInput", "Invalid target, SQL source, syntax or parameters.")
    try:
        _engine(salt, instance)
    except Exception:
        return reject("UnsupportedEngine", "Require SQL Server 2017-2025 EngineEdition 2, 3 or 4.")
    try:
        value = _count(salt, target, read, params)
        if operation == "get":
            return {"result": True, "value": value}
        if value > 1:
            raise ValueError
        if operation == "test":
            return {"result": True, "compliant": value == 1}
        if value == 0 and operation == "apply" and write.lstrip().lower().startswith("update"):
            # TOP (1) limits writes but does not identify a unique existing row.
            table, columns = marker
            key_probe = f"SELECT COUNT(*) AS value FROM {table} WHERE {columns[1]} = ?"
            if _count(salt, target, key_probe, (params[1],)) != 1:
                raise ValueError
    except Exception:
        return reject("ReadError", "Cannot verify the restricted marker count.")
    if value == 1:
        return _operation.outcome("noop", "Marker already matches", phase="read")
    planned = {"compliant": {"old": False, "new": True}}
    if test:
        return _operation.outcome("planned", "Marker change planned", planned, phase="preview")
    return _apply(salt, target, pillar, read, params, marker, write, planned)


# Serialize restricted writers in this database before taking range locks. No
# caller SQL or marker values are included in the application lock resource.
_LOCK = """
SET XACT_ABORT ON;
IF @@TRANCOUNT = 0 BEGIN TRANSACTION;
DECLARE @rc int;
EXEC @rc = sys.sp_getapplock @Resource = N'saltext-mssql:restricted-marker',
    @LockMode = 'Exclusive', @LockOwner = 'Transaction', @LockTimeout = ?;
IF ISNULL(@rc, -1) < 0 THROW 50000, 'Marker lock unavailable', 1;
"""


def _locked_count(cursor, database, table, columns, params):
    # This reversible switch surrounds generated SQL only. Never pass the
    # caller's SELECT to a session that can revert to the writer. Both public
    # preflight and independent post-commit read retain WITH NO REVERT.
    source = ".".join(f"[{part}]" for part in table.split("."))
    predicate = " AND ".join(f"[{column}] = ?" for column in columns)
    statement = f"""
        EXECUTE AS USER = 'saltext_mssql_reader';
        IF USER_NAME() <> N'saltext_mssql_reader' OR DB_NAME() <> ?
           OR NOT EXISTS ({_PROOF}) THROW 50000, 'Reader unavailable', 1;
        SELECT COUNT(*) AS value FROM {source} WITH (HOLDLOCK) WHERE {predicate};
        REVERT;
    """
    cursor.execute(statement, (database, *params))
    (row,) = cursor.fetchmany(2)
    (value,) = row
    if cursor.nextset() or type(value) is not int or value not in (0, 1):
        raise ValueError
    return value


def _apply(salt, target, pillar, read, params, marker, write, planned):
    database = target["database"]
    table, columns = marker
    phase = "connect"
    executed = False
    uncertain = False
    try:
        with closing(connect(target["instance_name"], pillar, target["timeout"], database,
                             restricted_reader=True)) as conn:
            conn.timeout = target["statement_timeout"]
            if (conn.autocommit is not True or type(conn.timeout) is not int
                    or conn.timeout != target["statement_timeout"]):
                raise ValueError
            conn.autocommit = False
            if conn.autocommit is not False:
                raise ValueError
            try:
                with closing(conn.cursor()) as cursor:
                    phase = "lock"
                    cursor.execute(_LOCK, (target["statement_timeout"] * 1000,))
                    if cursor.nextset():
                        raise ValueError
                    phase = "read"
                    if _locked_count(cursor, database, table, columns, params):
                        conn.rollback()
                        return _operation.outcome("noop", "Marker already matches", phase=phase)
                    if write.lstrip().lower().startswith("update"):
                        if not _locked_count(cursor, database, table, columns[1:], params[1:]):
                            raise ValueError
                    phase = "write"
                    cursor.execute(write, params)
                    affected = cursor.rowcount
                    while cursor.nextset():
                        pass
                    executed = True
                    phase = "verify"
                    if (_locked_count(cursor, database, table, columns, params) != 1
                            or type(affected) is not int or affected not in (-1, 1)):
                        raise ValueError
                phase = "commit"
                uncertain = True
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    uncertain = True
                raise
        phase = "verify"
        if _count(salt, target, read, params) != 1:
            raise ValueError
    except Exception:
        if executed:
            code = "VerificationError"
            message = ("Cannot confirm the marker. Inspect before retrying." if uncertain else
                       "Marker verification failed; rollback returned without error")
        elif phase in ("read", "connect", "lock"):
            code, message = "ReadError", "Cannot lock or verify the restricted marker count."
        else:
            code, message = "WriteError", "Write failed. Verify the outcome before retrying."
        return _operation.outcome("uncertain" if uncertain else "failed", message, code=code,
                                  stage=phase, phase=phase, set_executed=executed)
    return _operation.outcome("applied", "Marker change verified", planned, phase=phase)
