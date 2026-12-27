"""Read-only local report service diagnostics."""

import contextlib

from saltext.mssql.utils import _connection
from saltext.mssql.utils import _rs_catalog_provider as _catalog
from saltext.mssql.utils import _rs_ops_provider as _local
from saltext.mssql.utils import _rs_ops as _ops
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_rs_ops"


def __virtual__():
    if not is_windows():
        return False, "Report diagnostics require a local Windows Minion"
    return __virtualname__


def diagnostics(name="SSRS", limit=32):
    """
    Return local SSRS or PBIRS registration and SCM status, not HTTP reachability.

    Inspect metadata for at most 1-128 directory entries. No contents or paths
    are returned. A missing product is not an error.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_ops.diagnostics name=SSRS limit=32
    """
    try:
        if type(limit) is not int or not 1 <= limit <= 128:
            return {"result": False, "error": "Expected an integer limit from 1 to 128"}
        data = _local.registration(name)
    except Exception:
        return {"result": False, "error": "Check SSRS or PBIRS registration and local read rights"}
    data["web_accessible"] = None
    if data["installed"]:
        try:
            data.update(_ops.metadata(data["name"], limit))
        except Exception:
            return {"result": False, **data, "error": "Check local configuration and log metadata"}
    return {"result": True, **data}


_EXECUTIONS = """
SELECT COUNT_BIG(*), COUNT_BIG(CASE WHEN Status = N'rsSuccess' THEN 1 END)
FROM (
    SELECT TOP (10001) Status
    FROM dbo.ExecutionLog3
    WHERE TimeStart >= DATEADD(hour, ?, GETDATE()) AND TimeStart < GETDATE()
) AS bounded
"""


def execution_summary(database, name="SSRS", hours=24):
    """
    Count logged starts in the last 1-168 hours on the local SQL Server clock.

    Require the exact database configured for the local SSRS or PBIRS instance.
    Return total, succeeded and other counts, never individual log records.
    A failed read or more than 10000 rows returns result=False without counts.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_ops.execution_summary database=ReportServer name=SSRS hours=24
    """
    if type(hours) is not int or not 1 <= hours <= 168:
        return {"result": False, "error": "Expected an integer hours value from 1 to 168"}
    if not _catalog.valid_target(database, "MSSQLSERVER"):
        return {"result": False, "error": "Provide a simple report catalog database name"}
    report = _catalog.inspect(name, ())
    catalog = report.get("catalog", {})
    if not report["result"] or not catalog["initialized"] or catalog["database"] != database:
        return {"result": False, "error": "Check the local report catalog binding"}
    try:
        session = _connection.connect(catalog["instance_name"], __pillar__, database=database)
        with contextlib.closing(session) as conn:
            conn.timeout = 15
            with contextlib.closing(conn.cursor()) as cursor:
                cursor.execute(_EXECUTIONS, (-hours,))
                total, succeeded = cursor.fetchone()
    except Exception:
        return {"result": False, "error": "Check local SQL access and SELECT on dbo.ExecutionLog3"}
    if type(total) is not int or type(succeeded) is not int or not 0 <= succeeded <= total:
        return {"result": False, "error": "Invalid execution counts"}
    if total > 10000:
        return {"result": False, "error": "More than 10000 starts; use a shorter window"}
    return {
        "result": True,
        "hours": hours,
        "total": total,
        "succeeded": succeeded,
        "other": total - succeeded,
    }
