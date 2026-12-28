"""Salt execution module for local Microsoft SQL Server management."""
from __future__ import annotations
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from typing import Any

from saltext.mssql.utils import _odbc
from saltext.mssql.utils import _query as _guard
from saltext.mssql.utils import _preflight
from saltext.mssql.utils import _availability
from saltext.mssql.utils import _ha
from saltext.mssql.utils import _ha_service
from saltext.mssql.utils import _connection
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._discovery import snapshot as _snapshot, s3_capability as _s3_capability
from saltext.mssql.utils._discovery import discover_instances, installed_odbc_drivers
from saltext.mssql.utils._platform import is_windows
from saltext.mssql.utils._sql import execute_query, iter_rows as _iter_rows

log = logging.getLogger(__name__)
__virtualname__ = "win_mssql"

def __virtual__():
    if not is_windows():
        return False, "win_mssql is supported only on Windows Minions"
    return __virtualname__

def _query(statement, parameters=(), instance_name="MSSQLSERVER", database="master", timeout=5):
    conn = connect(instance_name, __pillar__, timeout, database)
    try:
        return execute_query(conn, statement, parameters)
    finally:
        conn.close()

def _error(exc: Exception) -> dict[str, Any]:
    log.warning("win_mssql operation failed: %s", exc)
    return {"result": False, "error": str(exc), "error_type": type(exc).__name__}

def prerequisites(instance_name="MSSQLSERVER", database_name=None):
    """Report Windows identities and effective SQL prerequisites without writes.

    Result indicates probe success, not authorization. Inspect each requirement.
    Specify a database to evaluate its backup permission.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql.prerequisites instance_name=MSSQLSERVER database_name=ERP
    """
    if not isinstance(instance_name, str) or not re.fullmatch(r"[A-Za-z0-9_$#]{1,16}", instance_name):
        return {"result": False, "error": "Invalid local instance"}
    windows = _preflight.windows(instance_name)
    sql = None
    try:
        if database_name is not None and (not isinstance(database_name, str) or not database_name.strip()):
            raise ValueError("Invalid database")
        with closing(connect(instance_name, __pillar__, 5, database_name or "master")) as conn:
            conn.timeout = 5
            rows = execute_query(conn, _preflight.SQL)["rows"]
        if len(rows) == 1:
            sql = rows[0]
    except Exception:
        # Never pass driver exception text or connection parameters to Salt.
        pass
    return {
        "result": sql is not None, "instance_name": instance_name, "windows": windows, "sql": sql,
        "error": None if sql is not None else "SQL prerequisite probe unavailable",
        "requirements": _preflight.requirements(sql, windows, database_name is not None),
    }


def discover():
    """
    Discover local SQL instances and installed Microsoft ODBC drivers.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql.discover
    """
    data = _snapshot(discover_instances, installed_odbc_drivers)
    if data["installed"] is None:
        return {**data, "result": False, "error": "Local instance discovery unavailable"}
    return {**data, "result": True}

def ping(instance_name="MSSQLSERVER", timeout=5):
    """
    Check connectivity to a local SQL Server instance.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql.ping
    """
    started = time.perf_counter()
    try:
        result = _query("SELECT CAST(1 AS int) AS connected, SYSUTCDATETIME() AS checked_at",
                        instance_name=instance_name, timeout=timeout)
        row = result["rows"][0] if result["rows"] else {}
        return {"result": True, "connected": row.get("connected") == 1,
                "instance_name": instance_name,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "checked_at": row.get("checked_at")}
    except Exception as exc:
        result = {"result": False, "error": "SQL connectivity probe failed",
                  "error_type": type(exc).__name__}
        if isinstance(exc, (_odbc.ODBCError, _connection.InvalidProfile)) and exc.args:
            for message in ("ODBC statement failed", "ODBC connection failed",
                            "Pillar compilation failed",
                            "SQL Authentication requires resolved credentials in protected Pillar."):
                if type(exc.args[-1]) is str and exc.args[-1] == message:
                    result["error"] = message
                    break
        missing = "Required Microsoft ODBC Driver 18 or 17 not found"
        if type(exc) is RuntimeError and exc.args == (missing,):
            result["error"] = missing
        log.warning("win_mssql ping: %s", result["error"])
        if isinstance(exc, _odbc.ODBCError) and len(exc.args) == 2:
            if exc.args[0] in ("HYT00", "HYT01", "S1T00", "HY008", "08001"):
                result["sqlstate"] = exc.args[0]
        return result

def server_info(instance_name="MSSQLSERVER", detailed=False):
    """Return local SQL Server version, edition, build, collation, and HA capability.

    Set ``detailed=True`` to extend ``server`` with CU, host, PID, startup time,
    uptime in seconds, authentication mode, feature flags and paths, and add a
    top-level ``services`` list with names, PIDs and status. Unavailable properties
    (including the backup path on some builds) are null. The default instance has
    a null SQL instance name; the top-level name retains the requested selector.

    Details require VIEW SERVER STATE on SQL Server 2019, or both VIEW SERVER
    PERFORMANCE STATE and VIEW SERVER SECURITY STATE on SQL Server 2022 and later.
    A failed read returns ``result=False`` without partial inventory.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql.server_info instance_name=MSSQLSERVER detailed=True
    """
    if type(detailed) is not bool:
        return {"result": False, "error": "detailed must be a boolean"}
    if not detailed:
        return _server_info(instance_name, __pillar__)

    from saltext.mssql.utils import _server_details

    try:
        with closing(connect(instance_name, __pillar__, 5, "master")) as conn:
            conn.timeout = 5
            (server,) = execute_query(conn, _server_details.SERVER)["rows"]
            services = execute_query(conn, _server_details.SERVICES)["rows"]
        if set(server) != _server_details.SERVER_FIELDS or not services or any(
            set(row) != _server_details.SERVICE_FIELDS for row in services
        ):
            raise ValueError("Incomplete server inventory")
    except Exception:
        return {"result": False, "error": "SQL Server details unavailable; check access and DMV permissions"}
    return {"result": True, "instance_name": instance_name, "server": server, "services": services}


def _server_info(instance_name, pillar, drivers=None):
    sql = """
        SELECT CAST(SERVERPROPERTY('MachineName') AS nvarchar(128)) AS machine_name,
               CAST(SERVERPROPERTY('ServerName') AS nvarchar(128)) AS server_name,
               CAST(SERVERPROPERTY('InstanceName') AS nvarchar(128)) AS instance_name,
               CAST(SERVERPROPERTY('Edition') AS nvarchar(128)) AS edition,
               CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(128)) AS product_version,
               CAST(SERVERPROPERTY('ProductLevel') AS nvarchar(128)) AS product_level,
               CAST(SERVERPROPERTY('EngineEdition') AS int) AS engine_edition,
               CAST(SERVERPROPERTY('Collation') AS nvarchar(128)) AS collation,
               CAST(SERVERPROPERTY('IsHadrEnabled') AS int) AS is_hadr_enabled,
               @@VERSION AS version_string
    """
    try:
        with closing(connect(instance_name, pillar, 5, "master", drivers=drivers)) as conn:
            conn.timeout = 5
            rows = execute_query(conn, sql)["rows"]
        return {"result": True, "instance_name": instance_name, "server": rows[0] if rows else {}}
    except Exception:
        log.warning("SQL Server metadata probe unavailable")
        return {"result": False, "error": "SQL Server metadata probe unavailable"}


_DATABASE_COLUMNS = """
    d.name, d.state_desc AS state, d.recovery_model_desc AS recovery_model,
    d.compatibility_level, d.collation_name, d.user_access_desc AS user_access,
    d.is_read_only, d.create_date, d.database_id, CAST(r.database_guid AS varchar(36)) AS database_guid,
    CASE WHEN d.owner_sid IS NOT NULL THEN SUSER_SNAME(d.owner_sid) END AS owner
"""
_FILE_FIELDS = ("logical_name", "file_type", "physical_name", "size_mb", "growth", "is_percent_growth")


_DATABASE_FIELDS = {
    "name", "state", "recovery_model", "compatibility_level", "collation_name", "user_access",
    "is_read_only", "create_date", "database_id", "database_guid", "owner",
}


_INVENTORY_OPTIONS = {
    "auto_close": "is_auto_close_on",
    "auto_shrink": "is_auto_shrink_on",
    "auto_create_statistics": "is_auto_create_stats_on",
    "auto_update_statistics": "is_auto_update_stats_on",
    "auto_update_statistics_async": "is_auto_update_stats_async_on",
    "read_committed_snapshot": "is_read_committed_snapshot_on",
    "snapshot_isolation": "snapshot_isolation_state_desc",
    "page_verify": "page_verify_option_desc",
}
_BACKUP_FIELDS = ("full_finish", "differential_finish", "log_finish")


def _database_rows(instance_name, name, files, system, options, size, backup):
    """Stream a single catalog query, checking for truncated and deferred results."""
    columns = _DATABASE_COLUMNS + ", COUNT(*) OVER () AS catalog_count"
    expected = _DATABASE_FIELDS | {"catalog_count"}
    source = "sys.databases AS d"
    params = ()
    if name is not None:
        # VIEW ANY DATABASE alone can hide offline databases. A left join
        # distinguishes a verified miss from an empty provider result.
        source = "(SELECT 1 AS anchor) AS probe LEFT JOIN sys.databases AS d ON d.name = ?"
        params = (name,)
        columns += """, CASE WHEN HAS_PERMS_BY_NAME(NULL, NULL, 'ALTER ANY DATABASE') = 1
                         OR HAS_PERMS_BY_NAME('master', 'DATABASE', 'CREATE DATABASE') = 1
                         THEN 1 ELSE 0 END AS can_confirm_absence"""
        expected.add("can_confirm_absence")
    source += " LEFT JOIN sys.database_recovery_status AS r ON r.database_id = d.database_id"
    if options:
        columns += "".join(f", d.{field} AS {key}" for key, field in _INVENTORY_OPTIONS.items())
        expected.update(_INVENTORY_OPTIONS)
    if backup:
        # Group before joining files. A reused database name must not inherit history.
        columns += """, r.database_guid AS inventory_guid,
                      h.full_finish, h.differential_finish, h.log_finish"""
        expected.update(("inventory_guid", *_BACKUP_FIELDS))
        source += """
            LEFT JOIN (
                SELECT database_guid,
                       MAX(CASE WHEN type = 'D' THEN backup_finish_date END) AS full_finish,
                       MAX(CASE WHEN type = 'I' THEN backup_finish_date END) AS differential_finish,
                       MAX(CASE WHEN type = 'L' THEN backup_finish_date END) AS log_finish
                FROM msdb.dbo.backupset
                WHERE type IN ('D','I','L') AND backup_finish_date IS NOT NULL
                  AND is_copy_only = 0 AND is_damaged = 0 AND is_snapshot = 0
                GROUP BY database_guid
            ) AS h ON h.database_guid = r.database_guid"""
    if size:
        columns += ", sizes.data_pages, sizes.log_pages"
        expected.update(("data_pages", "log_pages"))
        source += """ LEFT JOIN (
            SELECT database_id,
                   SUM(CASE WHEN type_desc = 'ROWS' THEN CAST(size AS bigint) END) AS data_pages,
                   SUM(CASE WHEN type_desc = 'LOG' THEN CAST(size AS bigint) END) AS log_pages
            FROM sys.master_files GROUP BY database_id
        ) AS sizes ON sizes.database_id = d.database_id"""
    order = "d.name"
    if files:
        columns += """, f.file_id, f.name AS logical_name, f.type_desc AS file_type,
                       f.physical_name, f.size / 128.0E0 AS size_mb, f.growth, f.is_percent_growth"""
        expected.update(("file_id", *_FILE_FIELDS))
        source += " LEFT JOIN sys.master_files AS f ON f.database_id = d.database_id"
        order += ", f.file_id"
    if not system:
        source += " WHERE d.database_id > 4"
    sql = f"SELECT {columns} FROM {source} ORDER BY {order}"
    with closing(connect(instance_name, __pillar__, 5, "master")) as conn:
        with closing(conn.cursor()) as cursor:
            cursor.execute(sql, params)
            fields = [field[0] for field in cursor.description]
            if set(fields) != expected or len(fields) != len(expected):
                raise ValueError
            total = seen = 0
            for row in _iter_rows(cursor, fields):
                if row.keys() != expected:
                    raise ValueError
                count = row.pop("catalog_count")
                if not seen:
                    total = count
                seen += 1
                if count != total or seen > total:
                    raise ValueError
                if name is not None:
                    visible = row.pop("can_confirm_absence")
                    if row["database_id"] is None:
                        if total != 1 or visible != 1 or any(v is not None for v in row.values()):
                            raise ValueError
                        continue
                    if row["name"] != name:
                        raise ValueError
                yield row
            if seen != total or (name is not None and not seen):
                raise ValueError
            if hasattr(cursor, "nextset") and cursor.nextset():
                raise ValueError


def _database_details(instance_name, files, name=None, *, system=True, options=False, size=False, backup=False):
    """Fold ordered file rows without merging conflicting database identities."""
    databases = []
    ids, names = set(), set()
    previous = None
    flags = (files, system, options, size, backup)
    if not all(type(flag) is bool for flag in flags):
        raise ValueError("Inventory switches must be boolean")
    with closing(_database_rows(instance_name, name, *flags)) as rows:
        for row in rows:
            database_id = row["database_id"]
            if (type(database_id) is not int or database_id < 1 or not row["name"]
                    or not row["create_date"]):
                raise ValueError
            if files:
                file_id = row.pop("file_id")
                file_data = {key: row.pop(key) for key in _FILE_FIELDS}
            if previous != row:
                if database_id in ids or row["name"] in names or (name is not None and databases):
                    raise ValueError
                ids.add(database_id)
                names.add(row["name"])
                previous = row
                databases.append({**row, "files": []} if files else row)
                last_file = 0
            elif not files or last_file is None:
                raise ValueError
            if files:
                if file_id is None:
                    if last_file or any(value is not None for value in file_data.values()):
                        raise ValueError
                else:
                    if type(file_id) is not int or file_id <= last_file:
                        raise ValueError
                    databases[-1]["files"].append(file_data)
                last_file = file_id
    from saltext.mssql.utils._database import settings

    for item in databases:
        item["settings"] = settings(item)
        if options:
            item["options"] = {key: item.pop(key) for key in _INVENTORY_OPTIONS}
        if backup:
            history = {key: item.pop(key) for key in _BACKUP_FIELDS}
            item["backup"] = history if item.pop("inventory_guid") else None
        if size:
            data, log_pages = item.pop("data_pages"), item.pop("log_pages")
            item["size"] = None if data is None or log_pages is None else {
                "data_mb": data / 128, "log_mb": log_pages / 128,
                "total_mb": (data + log_pages) / 128,
            }
    return databases


def _database_read_error():
    message = "Database inventory unavailable; check exact database name and catalog permissions"
    log.warning(message)
    return {"result": False, "error": message}


def database_list(instance_name="MSSQLSERVER", detailed=False, include_system=True, include_files=None,
        include_options=False, include_size=False, include_backup=False):
    """
    List visible databases in name order, including database_id, create_date
    and owner. Set detailed=True to include visible files in the same query.

    CLI Examples:

    .. code-block:: bash

        salt-call --local win_mssql.database_list
        salt-call --local win_mssql.database_list instance_name=ERP detailed=True
    """
    try:
        if type(detailed) is not bool:
            raise ValueError("detailed must be a boolean")
        files = detailed if include_files is None else include_files
        databases = _database_details(instance_name, files, system=include_system,
                                      options=include_options, size=include_size, backup=include_backup)
        return {"result": True, "instance_name": instance_name, "databases": databases}
    except Exception:
        return _database_read_error()


def database_info(name, instance_name="MSSQLSERVER", include_files=True,
        include_options=False, include_size=False, include_backup=False):
    """
    Return properties and file layout for one local database. Pass
    include_files=False to skip the file catalog and omit the files key.
    Use the exact catalog spelling. Confirming absence requires ALTER ANY
    DATABASE or CREATE DATABASE in master, including for offline databases.

    CLI Examples:

    .. code-block:: bash

        salt-call --local win_mssql.database_info master
        salt-call --local win_mssql.database_info ERP include_files=False
    """
    try:
        if (not isinstance(name, str) or not name.strip() or "\x00" in name
                or len(name.encode("utf-16-le")) > 256):
            raise ValueError("Invalid database name")
        if type(include_files) is not bool:
            raise ValueError("include_files must be a boolean")
        rows = _database_details(instance_name, include_files, name, options=include_options,
                                 size=include_size, backup=include_backup)
        result = {"result": True, "exists": bool(rows), "name": name, "instance_name": instance_name}
        if rows:
            result["database"] = rows[0]
            if include_files:
                result["files"] = rows[0].pop("files")
        return result
    except Exception:
        return _database_read_error()


def backup_freshness(database_name=None, instance_name="MSSQLSERVER"):
    """Return one row per visible user database, including those without backups.

    Use local SQL time, match by GUID across renames and exclude snapshot,
    copy-only and damaged backups. Requires
    visibility into database recovery metadata and msdb backup history.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql.backup_freshness database_name=ERP
    """
    if database_name is not None and (not isinstance(database_name, str) or not database_name.strip()):
        return {"result": False, "error": "Expected a non-empty database name"}
    clause = " AND d.name = ?" if database_name is not None else ""
    sql = """
        SELECT d.name AS database_name, d.recovery_model_desc AS recovery_model,
               CASE WHEN d.state_desc = 'ONLINE' AND r.database_guid IS NULL
                    THEN 'UNKNOWN' ELSE d.state_desc END AS state,
               h.full_finish, h.log_finish,
               DATEDIFF_BIG(second, h.full_finish, GETDATE()) AS full_age,
               DATEDIFF_BIG(second, h.log_finish, GETDATE()) AS log_age
        FROM sys.databases AS d
        LEFT JOIN sys.database_recovery_status AS r ON r.database_id = d.database_id
        OUTER APPLY (
            SELECT MAX(CASE WHEN b.type = 'D' THEN b.backup_finish_date END) AS full_finish,
                   MAX(CASE WHEN b.type = 'L' THEN b.backup_finish_date END) AS log_finish
            FROM msdb.dbo.backupset AS b
            WHERE b.database_guid = r.database_guid AND b.is_snapshot = 0
              AND b.type IN ('D', 'L') AND b.backup_finish_date IS NOT NULL
              AND b.is_copy_only = 0 AND b.is_damaged = 0
        ) AS h
        WHERE d.database_id > 4 AND d.source_database_id IS NULL
    """ + clause + " ORDER BY d.name"
    try:
        params = () if database_name is None else (database_name,)
        rows = _query(sql, params, instance_name=instance_name)["rows"]
        return {"result": True, "instance_name": instance_name, "databases": rows}
    except Exception:
        return {"result": False, "error": "Backup inventory or msdb history unavailable"}


def backup_history(database_name=None, instance_name="MSSQLSERVER", limit=100):
    """
    Read 1..5000 joined media rows from msdb, not distinct backup sets.
    Device paths and URLs are withheld.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql.backup_history limit=10
    """
    if type(limit) is not int or not 1 <= limit <= 5000:
        return {"result": False, "error": "limit must be an integer from 1 to 5000"}
    if database_name is not None and (not isinstance(database_name, str) or not database_name.strip()):
        return {"result": False, "error": "Expected a non-empty database name"}
    sql = f"""
        SELECT TOP ({limit}) bs.database_name,
               CASE bs.type WHEN 'D' THEN 'Full' WHEN 'I' THEN 'Differential'
                            WHEN 'L' THEN 'Log' ELSE bs.type END AS backup_type,
               bs.backup_start_date, bs.backup_finish_date, bs.backup_size,
               bs.compressed_backup_size, bs.is_copy_only, bs.has_backup_checksums,
               bmf.family_sequence_number, bmf.device_type
        FROM msdb.dbo.backupset AS bs
        LEFT JOIN msdb.dbo.backupmediafamily AS bmf ON bs.media_set_id = bmf.media_set_id
        WHERE (? IS NULL OR bs.database_name = ?)
        ORDER BY bs.backup_finish_date DESC, bs.backup_set_id DESC, bmf.mirror, bmf.family_sequence_number
    """
    try:
        rows = _query(sql, (database_name, database_name), instance_name=instance_name, database="msdb")["rows"]
        fields = ("database_name", "backup_type", "backup_start_date", "backup_finish_date",
                  "backup_size", "compressed_backup_size", "is_copy_only", "has_backup_checksums",
                  "family_sequence_number", "device_type")
        backups = [{key: row[key] for key in fields if key in row} for row in rows]
        return {"result": True, "instance_name": instance_name, "backups": backups}
    except Exception:
        return {"result": False, "error": "Backup history unavailable"}

def ag_status(instance_name="MSSQLSERVER"):
    """
    Read Always On replica state when the feature is available.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql.ag_status
    """
    sql = """
        SELECT ag.name AS availability_group, ar.replica_server_name,
               ars.role_desc AS role, ars.connected_state_desc AS connected_state,
               ars.synchronization_health_desc AS synchronization_health,
               ars.operational_state_desc AS operational_state
        FROM sys.availability_groups AS ag
        JOIN sys.availability_replicas AS ar ON ag.group_id = ar.group_id
        LEFT JOIN sys.dm_hadr_availability_replica_states AS ars ON ar.replica_id = ars.replica_id
        ORDER BY ag.name, ar.replica_server_name
    """
    try:
        rows = _query(sql, instance_name=instance_name)["rows"]
        return {"result": True, "instance_name": instance_name, "replicas": rows}
    except Exception as exc:
        return _error(exc)


def _sql_connect(instance, timeout, database):
    return connect(instance, __pillar__, timeout, database)


def _reader_connect(instance, timeout, database):
    return connect(instance, __pillar__, timeout, database, restricted_reader=True)


def query(statement, parameters=None, instance_name="MSSQLSERVER", database="master", timeout=5,
          statement_timeout=30, typed=False):
    """Run a restricted SELECT as the database user saltext_mssql_reader.

    Return result, columns, rows and rowcount, or a sanitized error and error_type.
    typed=True wraps cells as type/value, preserving decimal strings and binary hex.
    No fallback to the login. Use ? markers and a list of scalar parameters.
    timeout bounds login, statement_timeout bounds each ODBC statement in seconds.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql.query statement="SELECT DB_NAME() AS db" database=Reports
    """
    return _guard.run(_reader_connect, statement, parameters, instance_name, database,
                      timeout, statement_timeout, read=True, typed=typed)


def execute(statement, parameters=None, instance_name="MSSQLSERVER", database="master",
            confirm=False, timeout=30, statement_timeout=30):
    """Execute immediately under the login with literal confirm=True. No preview.

    Return result and first rowcount, or a sanitized error and error_type.
    timeout bounds login, statement_timeout bounds each ODBC statement in seconds.
    A failure does not guarantee rollback. Check state before retrying.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql.execute statement="SELECT 1" database=Reports confirm=True
    """
    if confirm is not True:
        return _guard.failure("InvalidInput", "Modifying SQL requires confirm=True.")
    return _guard.run(_sql_connect, statement, parameters, instance_name, database,
                      timeout, statement_timeout, read=False)


def inventory(max_workers=4):
    """
    Query up to four local instances concurrently in discovery order.
    Use max_workers=1 for sequential polling. Each probe owns its connection.

    CLI Examples:

    .. code-block:: bash

        salt-call --local win_mssql.inventory
        salt-call --local win_mssql.inventory max_workers=2
    """
    if type(max_workers) is not int or not 1 <= max_workers <= 4:
        return {"result": False, "error": "max_workers must be an integer from 1 to 4"}
    result = discover()
    if not result.get("result") or not result["instances"]:
        return result

    # Resolve Salt loader context on the calling thread, never in the workers.
    try:
        root = _connection.pillar_root(__pillar__)
    except Exception:
        root = None
    drivers = result["odbc_drivers"]
    items = result["instances"]

    def snapshot(item):
        if root is not None:
            try:
                return _connection.profile_snapshot(root, item["name"])
            except Exception:
                pass
        return None

    jobs = [(item, snapshot(item)) for item in items]

    def inspect_instance(job):
        item, pillar = job
        if pillar is None:
            return {**item, "server_info": None, "probe_status": "unavailable",
                    "error": "SQL Server metadata probe unavailable"}
        info = _server_info(item["name"], pillar, drivers)
        server = info.get("server")
        details = {**item, "server_info": server, "error": info.get("error"),
                   "probe_status": "available" if server else "unavailable"}
        if server:
            details.update(_s3_capability(server))
            for key in ("product_version", "edition"):
                if server.get(key):
                    details[key] = server[key]
            details["build"] = details.get("product_version")
        return details

    if root is None or len(items) == 1 or max_workers == 1:
        instances = [inspect_instance(job) for job in jobs]
    else:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(items))) as pool:
            instances = list(pool.map(inspect_instance, jobs))
    return {**result, "instances": instances}


def always_on(instance_name="MSSQLSERVER", enabled=None, allow_disable=False, confirm=False, test=False):
    """
    Inspect or configure Always On without restarting SQL Server.
    restart_required_after compares the desired setting with current SQL runtime.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql.always_on enabled=True test=True
    """
    from saltext.mssql.utils import _operation

    attempted = False
    try:
        if type(allow_disable) is not bool or type(confirm) is not bool:
            raise _ha.Refusal("allow_disable and confirm must be booleans")
        if enabled is not None and type(enabled) is not bool:
            raise _ha.Refusal("enabled must be a boolean")
        if type(test) is not bool or (enabled is not None and not test and confirm is not True):
            raise _ha.Refusal("Use test=True or confirm=True")
        with closing(connect(instance_name, __pillar__, 10, "master")) as conn:
            caps = _ha.capabilities(conn, "always_on")
            local = caps["instance_name"]
            if instance_name.casefold() != local.casefold():
                raise _ha.Refusal("The SQL instance does not match the requested WMI instance")
            status = _ha_service.setting(local)
            before, active = status["configured"], bool(caps["hadr"])
            changes = {}
            if enabled is not None and enabled != before:
                if not status["admin"]:
                    raise _ha.Refusal("Local Administrator rights are required")
                if enabled and not status["cluster"]:
                    raise _ha.Refusal("Start the local WSFC service before enabling Always On")
                if not enabled:
                    if allow_disable is not True:
                        raise _ha.Refusal("Disabling Always On requires allow_disable=True")
                    if _ha.one(conn, "SELECT TOP (1) name FROM sys.availability_groups", required=("name",)):
                        raise _ha.Refusal("Refusing to disable Always On while groups are hosted here")
                changes["configured"] = {"old": before, "new": enabled}
                if not test:
                    attempted = True
                    status = _ha_service.setting(local, enabled)
                    if status["configured"] != enabled:
                        raise _ha.Refusal("The WMI setting did not converge")
            pending = status["configured"] != active
            comment = "SQL Server restart required" if pending else "Always On configuration verified"
            if test and changes:
                comment = "Would change the local Always On configuration without a restart"
            facts = dict(configured=status["configured"], active=active, restart_required=pending,
                         restart_required_after=pending if enabled is None else enabled != active)
            if enabled is None:
                return dict(result=True, exists=True, item=dict(id={}, scope=dict(instance_name=local),
                            settings=dict(enabled=status["configured"]), state=facts))
            mode = "noop" if not changes else "planned" if test else "applied"
            return _operation.outcome(mode, comment, changes, **facts)
    except Exception as exc:
        if enabled is None:
            return dict(result=False, error=_ha.message(exc))
        return _operation.outcome("uncertain" if attempted else "failed", _ha.message(exc),
                                  code="unknown_outcome" if attempted else "preflight_failed",
                                  stage="apply" if attempted else "preflight")


def wait_for_ag(name, instance_name="MSSQLSERVER", role=None, retry_count=30, retry_interval=5):
    """
    Wait for WSFC group visibility or a specified local role. Counts include the first check.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql.wait_for_ag SalesAG role=SECONDARY
    """
    try:
        _ha.identifier(name)
        _ha.number(retry_count, "retry_count", 1, 3600)
        _ha.number(retry_interval, "retry_interval", 1, 3600)
        if role is not None:
            role = _ha.choice(role, ("PRIMARY", "SECONDARY"), "role")
        with closing(connect(instance_name, __pillar__, 10, "master")) as conn:
            caps = _ha.capabilities(conn, "group")
            for attempt in range(1, retry_count + 1):
                if role is None:
                    ready = bool(_availability.cluster_group(conn, name))
                else:
                    current = _availability.local_group(conn, caps, name)
                    ready = bool(current and current["local_role"] == role)
                if ready:
                    return {"result": True, "name": name, "attempts": attempt, "role": role}
                if attempt < retry_count:
                    time.sleep(retry_interval)
        return {"result": False, "attempts": retry_count, "error": "Availability group wait timed out"}
    except Exception as exc:
        return {"result": False, "error": _ha.message(exc)}
