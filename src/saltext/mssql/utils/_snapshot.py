"""Private catalog and DDL guards for native SQL Server snapshots."""

import ctypes
import ntpath
import os
import re
from collections.abc import Mapping

from saltext.mssql.utils import _sql
from saltext.mssql.utils._storage import check_destination
from saltext.mssql.utils._storage import Refusal
from saltext.mssql.utils._storage import ident


_CATALOG = """
SELECT {lookup}d.name, d.database_id, d.source_database_id, d.state_desc, d.is_read_only,
       CONVERT(nvarchar(33), d.create_date, 126) AS create_date, d.user_access,
       CONVERT(nvarchar(36), r.database_guid) AS database_guid,
       CONVERT(nvarchar(36), d.replica_id) AS replica_id,
       d.snapshot_isolation_state, d.is_read_committed_snapshot_on,
       CONVERT(int, SERVERPROPERTY('ProductMajorVersion')) AS major,
       CONVERT(int, SERVERPROPERTY('EngineEdition')) AS engine,
       IS_SRVROLEMEMBER('sysadmin') AS is_admin,
       (SELECT COUNT(*) FROM sys.dm_tran_database_transactions AS dt
        JOIN sys.dm_tran_session_transactions AS st ON dt.transaction_id = st.transaction_id
        WHERE dt.database_id = d.database_id AND st.is_user_transaction = 1) AS active_transactions
FROM sys.databases AS d
LEFT JOIN sys.database_recovery_status AS r ON r.database_id = d.database_id
WHERE d.name = ? OR {selector}
ORDER BY d.database_id
"""
_FILES = """
SELECT file_id, CONVERT(nvarchar(36), file_guid) AS file_guid, name, type_desc,
       physical_name, state_desc, is_sparse
FROM sys.master_files WHERE database_id = ? ORDER BY file_id
"""


def inventory(conn, source, target=None):
    """Resolve names exactly even on case/accent-insensitive server collations."""
    selector = "d.name = ?" if target else "d.source_database_id = DB_ID(?)"
    lookup = "DB_ID(?) AS target_id, " if target else ""
    sql = _CATALOG.format(selector=selector, lookup=lookup)
    params = (target, source, target) if target else (source, source)
    rows = _sql.execute_query(conn, sql, params)["rows"]
    matches = [row for row in rows if row["name"] == source]
    if len(matches) != 1 or matches[0]["source_database_id"] is not None:
        raise Refusal("Expected an exact, visible source database, not a snapshot")
    db = matches[0]
    if db["is_admin"] != 1:
        raise Refusal("Snapshot operations require sysadmin for complete metadata")
    if target:
        resolved = db["target_id"]
        others = [row["database_id"] for row in rows if row is not db]
        if resolved == db["database_id"] or others != ([] if resolved is None else [resolved]):
            raise Refusal("Cannot verify snapshot target identity")
    snapshots = []
    for row in rows:
        if row is db:
            continue
        if row["source_database_id"] != db["database_id"]:
            raise Refusal("Target is not a snapshot of this source; refusing replacement")
        if target and row["name"] != target:
            raise Refusal("Snapshot name does not exactly match the catalog")
        layout = _sql.execute_query(conn, _FILES, (row["database_id"],))["rows"]
        snapshots.append({**row, "files": layout})
    files = _sql.execute_query(conn, _FILES, (db["database_id"],))["rows"]
    # File lookups use recyclable numeric IDs. Do not mix two catalog generations.
    latest = _sql.execute_query(conn, sql, params)["rows"]
    if _metadata(rows) != _metadata(latest):
        raise Refusal("Snapshot inventory changed during file lookup; inspect the catalog again")
    counts = {row["database_id"]: row["active_transactions"] for row in latest}
    for item in [db, *snapshots]:
        item["active_transactions"] = counts[item["database_id"]]
    return {"database": db, "files": files, "snapshots": snapshots}


def _metadata(rows):
    return [{k: v for k, v in row.items() if k != "active_transactions"} for row in rows]


def _literal(value):
    return "N'" + value.replace("'", "''") + "'"


def _file_guard(name, files):
    """Match every source file exactly, including logs omitted from the CREATE list."""
    expected = []
    for item in files:
        kind = 0 if item["type_desc"] == "ROWS" else 1
        logical = item["name"].encode("utf-16le").hex()
        path = item["physical_name"].encode("utf-16le").hex()
        expected.append(
            f"({int(item['file_id'])}, {_literal(item['file_guid'])}, {kind}, 0x{logical}, 0x{path})"
        )
    return f"""
      AND DB_ID({_literal(name)}) IS NULL
      AND (SELECT COUNT(*) FROM sys.master_files WHERE database_id = d.database_id) = {len(files)}
      AND (SELECT COUNT(*) FROM sys.master_files AS f
           JOIN (VALUES {', '.join(expected)}) AS e(id, guid, kind, logical_name, path_bytes)
             ON f.file_id = e.id AND f.file_guid = e.guid AND f.type = e.kind
            AND CONVERT(varbinary(256), f.name) = e.logical_name
            AND CONVERT(varbinary(520), f.physical_name) = e.path_bytes
           WHERE f.database_id = d.database_id AND f.state = 0 AND f.is_sparse = 0) = {len(files)}"""


def _guard(db, ddl, extra=""):
    """Recheck source and workload in the DDL batch, without an explicit transaction."""
    if db["active_transactions"] != 0:
        raise Refusal("Active user transactions; retry in a quiet maintenance window")
    return f"""
IF @@TRANCOUNT = 0 AND EXISTS (
    SELECT 1 FROM sys.databases AS d
    JOIN sys.database_recovery_status AS r ON r.database_id = d.database_id
    WHERE d.database_id = {int(db['database_id'])}
      AND r.database_guid = {_literal(db['database_guid'])}
      AND CONVERT(varbinary(256), d.name) = CONVERT(varbinary(256), {_literal(db['name'])})
      AND CONVERT(nvarchar(33), d.create_date, 126) = {_literal(db['create_date'])}
      AND d.state = 0 AND d.is_read_only = 0 AND d.user_access = 0
      AND d.source_database_id IS NULL AND d.replica_id IS NULL
      AND d.snapshot_isolation_state = {int(db['snapshot_isolation_state'])}
      AND d.is_read_committed_snapshot_on = {int(db['is_read_committed_snapshot_on'])}{extra}
      AND NOT EXISTS (SELECT 1 FROM sys.dm_tran_database_transactions AS dt
          JOIN sys.dm_tran_session_transactions AS st ON dt.transaction_id = st.transaction_id
          WHERE dt.database_id = d.database_id AND st.is_user_transaction = 1))
BEGIN
    EXEC({_literal(ddl)});
END
ELSE
BEGIN
    THROW 51000, 'Snapshot prerequisites changed', 1;
END;"""


def plan(data, action, **args):
    db = data["database"]
    if db["major"] not in (14, 15, 16, 17) or db["engine"] not in (2, 3, 4):
        raise Refusal("Require local SQL Server 2017-2025 (EngineEdition 2, 3 or 4)")
    if (db["database_id"] <= 4 or db["state_desc"] != "ONLINE" or db["is_read_only"] != 0
            or db["user_access"] != 0 or db["replica_id"] is not None):
        raise Refusal("Require a writable ONLINE multi-user database outside an AG")
    if not db["database_guid"]:
        raise Refusal("Cannot verify source database identity")
    if db["snapshot_isolation_state"] not in (0, 1):
        raise Refusal("Snapshot isolation state is unknown or in transition")
    if action == "isolation":
        enabled = args["enabled"]
        current = db["snapshot_isolation_state"]
        if current == enabled:
            return {}, None
        changes = {"enabled": {"old": bool(current), "new": enabled}}
        option = "ON" if enabled else "OFF"
        ddl = f"ALTER DATABASE {ident(db['name'])} SET ALLOW_SNAPSHOT_ISOLATION {option}"
        return changes, _guard(db, ddl)
    return _create(data, **args)


def _path(value):
    if not isinstance(value, str):
        raise Refusal("Sparse file path must be a string")
    path = value.replace("/", "\\")
    if (not re.fullmatch(r"[A-Za-z]:\\.+\.ss", path, re.I | re.ASCII)
            or len(path.encode("utf-16le")) >= 520):
        raise Refusal("Use a local drive-qualified .ss file shorter than MAX_PATH")
    for component in path[3:].split("\\"):
        if (not component or component.endswith((".", " "))
                or re.search(r'[<>:"|?*\x00-\x1f]', component)
                or re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]",
                                component.split(".")[0].rstrip(), flags=re.I)):
            raise Refusal("Unsafe sparse file name or device")
    return path


def check_path(path):
    """Require a free leaf on fixed local NTFS with sparse-file support."""
    check_destination(path)
    fs = ctypes.create_unicode_buffer(32)
    flags = ctypes.c_uint32()
    if (os.name != "nt" or not ctypes.windll.kernel32.GetVolumeInformationW(
            path[:3], None, 0, None, None, ctypes.byref(flags), fs, len(fs))
            or fs.value != "NTFS" or not flags.value & 0x40):
        raise Refusal("Sparse files require a verified local NTFS volume")


def _create(data, name, files):
    db = data["database"]
    if db["engine"] not in (2, 3):
        raise Refusal("Native snapshots require EngineEdition 2 or 3 in this module")
    source = data["files"]
    rows = [f for f in source if f["type_desc"] == "ROWS"]
    if (not any(f["type_desc"] == "LOG" for f in source)
            or len({f["file_id"] for f in source}) != len(source)
            or len({f["file_guid"] for f in source}) != len(source)
            or any(not f["file_guid"] for f in source)):
        raise Refusal("Incomplete source file identity or missing log")
    if (not rows or rows[0]["file_id"] != 1 or any(
            f["type_desc"] not in ("ROWS", "LOG") or f["state_desc"] != "ONLINE"
            or f["is_sparse"] != 0 for f in source)):
        raise Refusal("Require online, non-sparse ROWS and LOG source files only")
    if not isinstance(files, Mapping) or set(files) != {f["name"] for f in rows}:
        raise Refusal("Map exactly the logical ROWS file names, excluding the log")
    paths = {f["name"]: _path(files[f["name"]]) for f in rows}
    if len({ntpath.normcase(p) for p in paths.values()}) != len(rows):
        raise Refusal("Duplicate sparse file name or destination")
    if data["snapshots"]:
        item = data["snapshots"][0]
        actual = {(f["file_id"], f["name"]): f["physical_name"] for f in item["files"]}
        expected = {(f["file_id"], f["name"]): paths[f["name"]] for f in rows}
        if (actual != expected or item["state_desc"] != "ONLINE" or item["is_read_only"] != 1
                or len(item["files"]) != len(paths) or any(
                    f["type_desc"] != "ROWS" or f["state_desc"] != "ONLINE" or f["is_sparse"] != 1
                    for f in item["files"])):
            raise Refusal("Snapshot state or sparse files differ; refusing replacement")
        return {}, None
    clauses = []
    for logical, path in paths.items():
        check_path(path)
        clauses.append(f"(NAME = {_literal(logical)}, FILENAME = {_literal(path)})")
    ddl = f"CREATE DATABASE {ident(name)} ON {', '.join(clauses)} AS SNAPSHOT OF {ident(db['name'])}"
    created = {"name": name, "source": db["name"], "files": paths}
    changes = {"snapshot": {"old": None, "new": created}}
    return changes, _guard(db, ddl, _file_guard(name, source))
