"""Read local SQL Server session metadata without retrieving SQL text."""

from contextlib import closing

from saltext.mssql.utils import _session_summary
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows
from saltext.mssql.utils._sql import execute_query

__virtualname__ = "win_mssql_session"

_PERMISSION = """
SELECT HAS_PERMS_BY_NAME(NULL, NULL,
    CASE WHEN CONVERT(int, SERVERPROPERTY('ProductMajorVersion')) >= 16
         THEN 'VIEW SERVER PERFORMANCE STATE' ELSE 'VIEW SERVER STATE' END) AS allowed
"""

_SESSIONS = """
SELECT TOP (?) s.session_id AS spid, s.host_name, s.login_name, s.program_name,
       s.status, DB_NAME(s.database_id) AS database_name, s.is_user_process,
       s.open_transaction_count, ISNULL(r.request_count, 0) AS request_count,
       CONVERT(bit, ISNULL(r.blocked, 0)) AS blocked,
       r.request_id, r.status AS request_status, r.command,
       r.total_elapsed_time AS duration_ms, r.cpu_time AS cpu_ms,
       r.reads, r.logical_reads, r.writes, r.wait_type, r.wait_time AS wait_ms,
       r.blocking_session_id
FROM sys.dm_exec_sessions AS s
CROSS JOIN (SELECT CAST(? AS nvarchar(128)) AS database_name,
                   CAST(? AS nvarchar(128)) AS login_name) AS f
LEFT JOIN (
    SELECT session_id, request_id, status, command, total_elapsed_time, cpu_time,
           reads, logical_reads, writes, wait_type, wait_time, blocking_session_id,
           COUNT(*) OVER (PARTITION BY session_id) AS request_count,
           MAX(CASE WHEN blocking_session_id <> 0 THEN 1 ELSE 0 END)
               OVER (PARTITION BY session_id) AS blocked,
           ROW_NUMBER() OVER (PARTITION BY session_id
                              ORDER BY total_elapsed_time DESC, request_id) AS rn
    FROM sys.dm_exec_requests
) AS r ON r.session_id = s.session_id AND r.rn = 1
WHERE s.session_id <> @@SPID
  AND (f.database_name IS NULL OR DB_NAME(s.database_id) = f.database_name)
  AND (f.login_name IS NULL OR s.login_name = f.login_name)
  AND (? = 1 OR s.is_user_process = 1)
  AND (? = 0 OR r.request_id IS NOT NULL)
  AND ISNULL(r.total_elapsed_time, 0) >= ?
ORDER BY s.session_id
"""


def __virtual__():
    if not is_windows():
        return False, "win_mssql_session requires a Windows Minion"
    return __virtualname__


def list(
    instance_name="MSSQLSERVER",
    database=None,
    login=None,
    include_system=False,
    active_only=False,
    min_duration_seconds=0,
    limit=500,
):
    """Return result, sessions ordered by SPID and a truncated flag, or a safe error.

    Excludes this connection. Filter by current session database and login using
    SQL equality. Hidden database names may be null. Active means a request exists;
    positive minimum duration excludes idle sessions. For MARS, request_count and
    blocked cover all requests, while metrics and blocking_session_id describe
    the longest request (lowest request ID breaks ties). No SQL text is read.
    Use an integer limit of 1 to 10000 and duration of 0 to 2147483 seconds.
    Requires VIEW SERVER STATE (VIEW SERVER PERFORMANCE STATE on SQL Server 2022+).

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_session.list instance_name=ERP active_only=True limit=100
    """
    if (
        not isinstance(include_system, bool)
        or not isinstance(active_only, bool)
        or type(limit) is not int
        or not 1 <= limit <= 10000
        or type(min_duration_seconds) is not int
        or not 0 <= min_duration_seconds <= 2147483
    ):
        return {"result": False, "error": "Invalid session flags, limit or duration"}
    try:
        for value in (database, login):
            if value is not None and (
                not isinstance(value, str)
                or not value.strip()
                or "\x00" in value
                or len(value.encode("utf-16-le")) > 256
            ):
                return {"result": False, "error": "Invalid session database or login filter"}
        params = (
            limit + 1,
            database,
            login,
            int(include_system),
            int(active_only),
            min_duration_seconds * 1000,
        )
        with closing(connect(instance_name, __pillar__, 10, "master")) as conn:
            conn.timeout = 10
            if execute_query(conn, _PERMISSION)["rows"] != [{"allowed": 1}]:
                return {
                    "result": False,
                    "error": "Requires VIEW SERVER STATE or VIEW SERVER PERFORMANCE STATE (2022+)",
                }
            rows = execute_query(conn, _SESSIONS, params)["rows"]
        return {"result": True, "sessions": rows[:limit], "truncated": len(rows) > limit}
    except Exception:
        return {"result": False, "error": "Cannot read SQL Server session metadata"}


def summary(instance_name="MSSQLSERVER", include_system=False):
    """Count total, active, sleeping and blocked sessions by database, login, program and host.

    Excludes this connection. Multiple active requests count once per session.
    No SQL text is collected. Requires VIEW SERVER STATE on SQL Server 2019
    or VIEW SERVER PERFORMANCE STATE on SQL Server 2022 and later.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_session.summary include_system=False
    """
    return _session_summary.summary(__pillar__, instance_name, include_system)
