"""Private tempdb catalog guards and explicit file plans."""

import os
from collections.abc import Mapping
from contextlib import closing

from saltext.mssql.utils._connection import _local_server
from saltext.mssql.utils._sql import execute_query
from saltext.mssql.utils._sql import quote_identifier


class Refusal(ValueError):
    """Fixed operator-safe reason."""


_TARGET = """
SELECT CONVERT(nvarchar(128), SERVERPROPERTY('ComputerNamePhysicalNetBIOS')) AS host,
       COALESCE(CONVERT(nvarchar(128), SERVERPROPERTY('InstanceName')), N'MSSQLSERVER') AS instance
WHERE DB_ID() = 2 AND DB_NAME() = N'tempdb'
  AND IS_SRVROLEMEMBER('sysadmin') = 1
  AND CONVERT(int, SERVERPROPERTY('ProductMajorVersion')) = 15
  AND CONVERT(int, SERVERPROPERTY('EngineEdition')) IN (2, 3)
  AND CONVERT(int, SERVERPROPERTY('IsClustered')) = 0
  AND CONVERT(int, SERVERPROPERTY('IsHadrEnabled')) = 0
  AND NOT EXISTS (
      SELECT 1 FROM tempdb.sys.database_files f
      LEFT JOIN sys.master_files m ON m.database_id = 2 AND m.file_id = f.file_id
      WHERE m.file_id IS NULL OR m.type <> f.type OR m.name <> f.name
         OR m.physical_name <> f.physical_name OR m.state <> 0 OR f.state <> 0
         OR m.growth <> f.growth OR m.is_percent_growth <> f.is_percent_growth
         OR m.max_size <> f.max_size OR f.is_read_only = 1)
"""


def snapshot(conn, instance_name, reader):
    rows = execute_query(conn, _TARGET)["rows"]
    if (len(rows) != 1 or not rows[0]["host"]
            or rows[0]["host"].upper() != os.environ.get("COMPUTERNAME", "").upper()
            or rows[0]["instance"].upper() != instance_name.upper()):
        raise Refusal("Cannot verify local standalone SQL Server 2019 and tempdb catalog")
    files = reader(conn)["files"]
    if (len({item["name"].casefold() for item in files}) != len(files)
            or len({item["file_id"] for item in files}) != len(files)):
        raise Refusal("Ambiguous tempdb files")
    return {item["name"]: item for item in files}


def plan(before, files):
    changes = {}
    for name, options in files.items():
        if name not in before:
            raise Refusal("Use exact existing tempdb logical names")
        item = before[name]
        for key in ("size_mb", "growth_mb"):
            if key not in options:
                continue
            size = key == "size_mb"
            old = item["configured_size_mb" if size else key]
            if not size and old is None:
                old = {"percent": item["growth_percent"]}
            value = options[key]
            if old == value:
                continue
            limit = item["max_size_mb"]
            if limit != "unlimited" and value > limit:
                raise Refusal("Requested setting exceeds file maximum")
            if size and value <= max(old, item["current_size_mb"]):
                raise Refusal("New size must exceed configured and current size")
            changes.setdefault(name, {})[key] = {"old": old, "new": value}
    return changes


def validate(files, instance_name, confirm, test):
    if type(confirm) is not bool or type(test) is not bool or not (test or confirm):
        raise Refusal("Use literal test=True to preview or confirm=True to apply")
    _local_server(instance_name)
    if not isinstance(files, Mapping) or not files:
        raise Refusal("Specify a nonempty logical file mapping")
    seen = set()
    for name, options in files.items():
        if (type(name) is not str or not name or name.strip() != name
                or any(ord(c) < 32 for c in name) or len(name.encode("utf-16le")) > 256
                or name.casefold() in seen):
            raise Refusal("Invalid or ambiguous logical file name")
        seen.add(name.casefold())
        if (not isinstance(options, Mapping) or not options
                or set(options) - {"size_mb", "growth_mb"}
                or any(type(v) is not int or not 1 <= v <= 2097151 for v in options.values())):
            raise Refusal("Use size_mb and/or growth_mb integers from 1 through 2097151")


def _modify(conn, instance_name, item, key, value):
    # One property per autocommit. Check the original file and both sizes
    # again in the batch; administrators must still serialize changes.
    option = {"size_mb": "SIZE", "growth_mb": "FILEGROWTH"}[key]
    statement = f"""
        IF NOT EXISTS (
            SELECT 1 FROM ({_TARGET}) AS target
            CROSS JOIN tempdb.sys.database_files AS f
            JOIN sys.master_files AS m ON m.file_id = f.file_id AND m.database_id = 2
            WHERE target.host = ? AND target.instance = ?
              AND f.file_id = ? AND f.name = ? AND f.physical_name = ? AND f.type = ?
              AND m.size = ? AND f.size = ? AND f.growth = ?
              AND f.is_percent_growth = ? AND f.max_size = ?
        )
        BEGIN
            THROW 50000, 'Tempdb file preconditions changed', 1;
        END;
        ALTER DATABASE [tempdb] MODIFY FILE
            (NAME = {quote_identifier(item['name'])}, {option} = {value}MB);
    """
    percent = item["growth_percent"]
    maximum = item["max_size_mb"]
    params = (
        os.environ["COMPUTERNAME"], instance_name, item["file_id"], item["name"], item["path"],
        0 if item["type"] == "data" else 1, int(item["configured_size_mb"] * 128),
        int(item["current_size_mb"] * 128),
        percent if percent is not None else int(item["growth_mb"] * 128),
        int(percent is not None), -1 if maximum == "unlimited" else int(maximum * 128),
    )
    with closing(conn.cursor()) as cursor:
        cursor.execute(statement, params)
        while cursor.nextset():
            pass


def _stable(files):
    return {name: {k: v for k, v in item.items() if k != "used_mb"}
            for name, item in files.items()}


def apply(conn, instance_name, reader, before, delta, changes, status):
    expected = _stable(before)
    for name, fields in delta.items():
        for key, diff in fields.items():
            item = expected[name]
            value = diff["new"]
            status.update(phase="write", uncertain=True)
            failed = False
            try:
                _modify(conn, instance_name, item, key, value)
            except Exception:
                failed = True
            status["phase"] = "verify"
            after = snapshot(conn, instance_name, reader)
            if key == "size_mb":
                item.update(configured_size_mb=value, current_size_mb=value)
            else:
                item.update(growth_mb=value, growth_percent=None)
            if _stable(after) != expected:
                raise Refusal("Tempdb readback mismatch")
            if failed:
                status["observed"] = {name: {key: diff}}
                raise Refusal("Unconfirmed tempdb operation")
            changes.setdefault(name, {})[key] = diff
            status["uncertain"] = False


def check_rows(rows):
    for row in rows:
        if (any(type(row[k]) is not int for k in (
                "file_id", "configured", "current_pages", "growth", "max_size"))
                or row["file_id"] <= 0 or not row["physical_name"] or not row["name"]
                or not 0 < row["configured"] <= row["current_pages"]
                or type(row["is_percent_growth"]) is not bool or row["growth"] < 0
                or row["max_size"] < -1
                or 0 < row["max_size"] < row["current_pages"]):
            raise Refusal("Invalid tempdb file metadata")


def projection(files, instance):
    """Never turn runtime growth, fractional pages or a percentage into a size request."""
    settings, omitted = {}, {}
    if (len({item["name"].casefold() for item in files}) != len(files)
            or len({item["file_id"] for item in files}) != len(files)):
        return {"settings": {}, "omitted": {"files": "ambiguous"}}
    for item in files:
        name = item["name"]
        for field in ("size_mb", "growth_mb"):
            value = item["configured_size_mb" if field == "size_mb" else field]
            if value is None:
                reason = "percent"
            elif not value.is_integer():
                reason = "fractional_mib"
            else:
                try:
                    validate({name: {field: int(value)}}, instance, False, True)
                except Refusal:
                    reason = "unsupported"
                else:
                    settings.setdefault(name, {})[field] = int(value)
                    continue
            omitted.setdefault(name, {})[field] = reason
    return {"settings": {"files": settings} if settings else {}, "omitted": omitted}
