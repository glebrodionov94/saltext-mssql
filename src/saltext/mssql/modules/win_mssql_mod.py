"""Salt execution module for local Microsoft SQL Server management."""
from __future__ import annotations
import logging
import re
import time
from typing import Any
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._discovery import discover_instances, installed_odbc_drivers
from saltext.mssql.utils._platform import is_windows
from saltext.mssql.utils._sql import execute_query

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

def discover():
    """Discover local SQL instances and installed Microsoft ODBC drivers."""
    try:
        return {"result": True, "instances": discover_instances(), "odbc_drivers": installed_odbc_drivers()}
    except Exception as exc:
        return _error(exc)

def ping(instance_name="MSSQLSERVER", timeout=5):
    """Check connectivity to a local SQL Server instance."""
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
        return _error(exc)

def server_info(instance_name="MSSQLSERVER"):
    """Return local SQL Server version, edition, build, collation, and HA capability."""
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
        rows = _query(sql, instance_name=instance_name)["rows"]
        return {"result": True, "instance_name": instance_name, "server": rows[0] if rows else {}}
    except Exception as exc:
        return _error(exc)

def database_list(instance_name="MSSQLSERVER"):
    """List local databases and primary state properties."""
    sql = """
        SELECT name, state_desc AS state, recovery_model_desc AS recovery_model,
               compatibility_level, collation_name, user_access_desc AS user_access,
               is_read_only, create_date
        FROM sys.databases ORDER BY name
    """
    try:
        return {"result": True, "instance_name": instance_name,
                "databases": _query(sql, instance_name=instance_name)["rows"]}
    except Exception as exc:
        return _error(exc)

def database_info(name, instance_name="MSSQLSERVER"):
    """Return properties and file layout for one local database."""
    sql = """
        SELECT name, state_desc AS state, recovery_model_desc AS recovery_model,
               compatibility_level, collation_name, user_access_desc AS user_access,
               is_read_only, create_date, SUSER_SNAME(owner_sid) AS owner
        FROM sys.databases WHERE name = ?
    """
    files_sql = """
        SELECT name AS logical_name, type_desc AS file_type, physical_name,
               size * 8 / 1024 AS size_mb, growth, is_percent_growth
        FROM sys.master_files WHERE database_id = DB_ID(?) ORDER BY file_id
    """
    try:
        rows = _query(sql, (name,), instance_name=instance_name)["rows"]
        if not rows:
            return {"result": True, "exists": False, "name": name, "instance_name": instance_name}
        files = _query(files_sql, (name,), instance_name=instance_name)["rows"]
        return {"result": True, "exists": True, "name": name, "instance_name": instance_name,
                "database": rows[0], "files": files}
    except Exception as exc:
        return _error(exc)

def backup_history(database_name=None, instance_name="MSSQLSERVER", limit=100):
    """Read recent backup history from msdb."""
    limit = max(1, min(int(limit), 5000))
    sql = f"""
        SELECT TOP ({limit}) bs.database_name,
               CASE bs.type WHEN 'D' THEN 'Full' WHEN 'I' THEN 'Differential'
                            WHEN 'L' THEN 'Log' ELSE bs.type END AS backup_type,
               bs.backup_start_date, bs.backup_finish_date, bs.backup_size,
               bs.compressed_backup_size, bs.is_copy_only, bs.has_backup_checksums,
               bmf.physical_device_name
        FROM msdb.dbo.backupset AS bs
        LEFT JOIN msdb.dbo.backupmediafamily AS bmf ON bs.media_set_id = bmf.media_set_id
        WHERE (? IS NULL OR bs.database_name = ?)
        ORDER BY bs.backup_finish_date DESC
    """
    try:
        rows = _query(sql, (database_name, database_name), instance_name=instance_name, database="msdb")["rows"]
        return {"result": True, "instance_name": instance_name, "backups": rows}
    except Exception as exc:
        return _error(exc)

def ag_status(instance_name="MSSQLSERVER"):
    """Read Always On replica state when the feature is available."""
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

def agent_jobs(instance_name="MSSQLSERVER"):
    """Read SQL Agent jobs and most recent outcome from msdb."""
    sql = """
        SELECT j.name, j.enabled, j.date_created, j.date_modified,
               h.run_status AS last_run_status, h.run_date AS last_run_date,
               h.run_time AS last_run_time, h.message AS last_run_message
        FROM msdb.dbo.sysjobs AS j
        OUTER APPLY (
            SELECT TOP (1) run_status, run_date, run_time, message
            FROM msdb.dbo.sysjobhistory
            WHERE job_id = j.job_id AND step_id = 0 ORDER BY instance_id DESC
        ) AS h ORDER BY j.name
    """
    try:
        rows = _query(sql, instance_name=instance_name, database="msdb")["rows"]
        return {"result": True, "instance_name": instance_name, "jobs": rows}
    except Exception as exc:
        return _error(exc)

def query(statement, parameters=None, instance_name="MSSQLSERVER", database="master", timeout=5):
    """Execute one read-only SELECT statement against the local instance."""
    normalized = statement.lstrip()
    if not re.match(r"(?is)^SELECT\b", normalized):
        return {"result": False, "error": "query() accepts SELECT statements only; use execute() with confirm=True for changes."}
    if ";" in normalized.rstrip().rstrip(";"):
        return {"result": False, "error": "query() accepts one statement only."}
    try:
        return {"result": True, **_query(statement, parameters or (), instance_name, database, timeout)}
    except Exception as exc:
        return _error(exc)

def execute(statement, parameters=None, instance_name="MSSQLSERVER", database="master",
            confirm=False, timeout=30):
    """Execute modifying SQL only when confirm=True is explicit."""
    if confirm is not True:
        return {"result": False, "error": "Modifying SQL requires confirm=True. No statement was executed."}
    try:
        conn = connect(instance_name, __pillar__, timeout, database)
        try:
            cursor = conn.cursor()
            try:
                cursor.execute(statement, tuple(parameters or ()))
                return {"result": True, "rowcount": int(cursor.rowcount)}
            finally:
                cursor.close()
        finally:
            conn.close()
    except Exception as exc:
        return _error(exc)

def inventory():
    """Collect a compact inventory from all locally discovered instances."""
    result = discover()
    if not result.get("result"):
        return result
    instances = []
    for item in result["instances"]:
        info = server_info(item["name"])
        instances.append({**item, "server_info": info.get("server"), "error": info.get("error")})
    return {"result": True, "instances": instances, "odbc_drivers": result["odbc_drivers"]}
