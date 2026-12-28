"""Inspect and manage local SQL Server tempdb files."""

from contextlib import closing

from saltext.mssql.utils import _tempdb_manage as _manage
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._database import failure as _failure, progress as _progress
from saltext.mssql.utils._operation import outcome as _outcome
from saltext.mssql.utils._platform import is_windows
from saltext.mssql.utils._sql import execute_query

__virtualname__ = "win_mssql_tempdb"

_FILES = """
    SELECT f.file_id, f.name, f.type_desc, f.physical_name,
           m.size AS configured, f.size AS current_pages,
           f.growth, f.is_percent_growth, f.max_size,
           CASE WHEN f.type = 0 THEN FILEPROPERTY(f.name, 'SpaceUsed') END AS used_pages
      FROM tempdb.sys.database_files AS f
      LEFT JOIN sys.master_files AS m
        ON m.database_id = DB_ID() AND m.file_id = f.file_id
     ORDER BY f.file_id
"""


def __virtual__():
    if not is_windows():
        return False, "win_mssql_tempdb requires Windows"
    return __virtualname__


def _file(row):
    percent = row["is_percent_growth"]
    maximum = row["max_size"]
    used = row["used_pages"]
    return {
        "file_id": row["file_id"],
        "name": row["name"],
        "type": "data" if row["type_desc"] == "ROWS" else "log",
        "path": row["physical_name"],
        "configured_size_mb": row["configured"] / 128,
        "current_size_mb": row["current_pages"] / 128,
        "growth_mb": None if percent else row["growth"] / 128,
        "growth_percent": row["growth"] if percent else None,
        "max_size_mb": "unlimited" if maximum == -1 else maximum / 128,
        "used_mb": None if used is None else used / 128,
    }


def _inventory(rows):
    if {row["type_desc"] for row in rows} != {"ROWS", "LOG"} or any(
        row["configured"] is None for row in rows
    ):
        raise ValueError("Incomplete tempdb catalog")
    files = [_file(row) for row in rows]
    data = [item for item in files if item["type"] == "data"]
    logs = [item for item in files if item["type"] == "log"]
    usage = [item["used_mb"] for item in data]
    totals = {
        "configured_size_mb": sum(item["configured_size_mb"] for item in files),
        "current_size_mb": sum(item["current_size_mb"] for item in files),
        "data_size_mb": sum(item["current_size_mb"] for item in data),
        "log_size_mb": sum(item["current_size_mb"] for item in logs),
        "data_used_mb": None if None in usage else sum(usage),
    }
    return {"result": True, "files": files, "totals": totals}


def info(instance_name="MSSQLSERVER"):
    """Return result, tempdb files and totals in MB (128 SQL pages per MB).

    Settings include only positive whole MiB fields; see omitted for exclusions.
    Configured size is the startup size in sys.master_files. Current size
    includes growth since startup. Data and log size totals are current.
    Growth is in MB or percent; zero growth or maximum means no growth.
    A maximum of ``unlimited`` remains subject to engine and disk limits.
    Usage counts allocated data pages, not log usage. Missing usage makes
    the data usage total null, not zero. Requires access to
    tempdb and visibility of its sys.master_files rows. On failure return
    result=False and a sanitized error.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_tempdb.info instance_name=MSSQLSERVER
    """
    try:
        with closing(connect(instance_name, __pillar__, 15, "tempdb")) as conn:
            current = _read(conn, managing=False, instance_name=instance_name)
            return {"result": True, "exists": True, "item": {
                "id": {"name": "tempdb"}, "scope": {"instance_name": instance_name},
                "state": {"files": current["files"], "totals": current["totals"]},
                "settings": current["settings"], "metadata": {"omitted": current["omitted"]},
            }}
    except Exception:
        return {
            "result": False,
            "error": "Cannot read tempdb files; check access and catalog visibility",
        }


def _read(conn, managing=True, instance_name=None):
    rows = execute_query(conn, _FILES)["rows"]
    current = _inventory(rows)
    try:
        _manage.check_rows(rows)
    except _manage.Refusal:
        if managing:
            raise
        return {**current, "settings": {}, "omitted": {"files": "invalid_metadata"}}
    if managing:
        return current
    return {**current, **_manage.projection(current["files"], instance_name)}


def manage(settings, instance_name="MSSQLSERVER", confirm=False, test=False):
    """Manage explicit existing tempdb files on local standalone SQL Server 2019.

    Use positive whole size_mb (startup size, increases only) and/or growth_mb.
    Require sysadmin and exclusive administration. Use confirm=True to apply.
    Return result (True with a plan for preview or changes for verified success or no-op,
    False on failure), changes and comment. Partial writes are not rolled back.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_tempdb.manage settings='{"files":{"tempdev":{"growth_mb":64}}}' test=True
    """
    changes = {}
    status = _progress(test)
    try:
        if not isinstance(settings, dict) or set(settings) != {"files"}:
            raise _manage.Refusal("Expected settings with a files mapping")
        files = settings["files"]
        _manage.validate(files, instance_name, confirm, test)
        with closing(connect(instance_name, __pillar__, 15, "tempdb")) as conn:
            conn.timeout = 60
            before = _manage.snapshot(conn, instance_name, _read)
            delta = _manage.plan(before, files)
            if not delta:
                return _outcome("noop", "Tempdb already matches", {}, **_progress(test, "noop"))
            if test:
                return _outcome("planned", "Would modify tempdb files", {"files": delta}, **_progress(test, "preview"))
            _manage.apply(conn, instance_name, _read, before, delta, changes, status)
        return _outcome("applied", "Verified tempdb files", {"files": changes}, **_progress(test, "complete"))
    except _manage.Refusal as exc:
        message = str(exc)
    except Exception:
        message = "Cannot inspect tempdb files"
    if status["uncertain"] or changes:
        message = "Tempdb update failed or uncertain; inspect files before retrying"
    return _failure(status, message, {"files": changes} if changes else {})
