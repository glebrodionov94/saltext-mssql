"""Read local SQL Server tempdb file settings and allocation."""

from contextlib import closing

from saltext.mssql.utils._connection import connect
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
            return _inventory(execute_query(conn, _FILES)["rows"])
    except Exception:
        return {
            "result": False,
            "error": "Cannot read tempdb files; check access and catalog visibility",
        }
