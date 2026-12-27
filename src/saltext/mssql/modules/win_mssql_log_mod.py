"""Read numeric SQL Server error headers without returning message text."""

import heapq
import re
from contextlib import closing
from datetime import timedelta

from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_log"

_HEADER = re.compile(r"Error: ([0-9]{1,10}), Severity: ([0-9]{1,2}), State: ([0-9]{1,3})\.")


def __virtual__():
    if not is_windows():
        return False, "win_mssql_log requires Windows"
    return __virtualname__


def _headers(cursor, start, end):
    for stamp, _, text in cursor:
        if start <= stamp <= end:
            match = _HEADER.fullmatch(text.strip())
            if match:
                error, severity, state = map(int, match.groups())
                if 0 < error <= 2147483647 and severity <= 25 and state <= 255:
                    yield stamp, error, severity, state


def errors(instance_name="MSSQLSERVER", hours=24, limit=50):
    """Return newest matching English headers from the current engine log.

    Use integer hours (1-168) and limit (1-500). Timestamps are ISO server
    local time. Only full English Error/Severity/State lines are recognized;
    localized messages, archives, SQL Agent and unlogged failures are excluded.
    The procedure can scan the entire current log. Requires VIEW SERVER STATE
    on SQL Server 2019 or VIEW ANY ERROR LOG on SQL Server 2022 and later.

    Result indicates read success, not server health. Returns errors, coverage
    and truncated (more matching headers than limit), or a safe error on failure.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_log.errors instance_name=MSSQLSERVER hours=24 limit=50
    """
    if type(hours) is not int or not 1 <= hours <= 168:
        return {"result": False, "error": "Expected integer hours from 1 to 168"}
    if type(limit) is not int or not 1 <= limit <= 500:
        return {"result": False, "error": "Expected integer limit from 1 to 500"}
    try:
        return _read(instance_name, hours, limit)
    except Exception:
        return {"result": False, "error": "Cannot read SQL Server error log; check access and format"}


def _read(instance_name, hours, limit):
    with closing(connect(instance_name, __pillar__, 15)) as conn:
        conn.timeout = 15
        with closing(conn.cursor()) as cursor:
            cursor.execute("SELECT SYSDATETIME()")
            now = cursor.fetchone()[0]
            start = now - timedelta(hours=hours)
            cursor.execute("EXEC master.sys.sp_readerrorlog 0, 1, N'Error:', N'Severity:'")
            rows = heapq.nlargest(limit + 1, _headers(cursor, start, now))
            if cursor.nextset():
                raise ValueError("Unexpected log result set")
    return {
        "result": True,
        "coverage": (
            "Current engine log, English numeric headers only; "
            "no matches is not evidence of no failures."
        ),
        "truncated": len(rows) > limit,
        "errors": [
            {"timestamp": stamp.isoformat(), "error": error, "severity": severity, "state": state}
            for stamp, error, severity, state in rows[:limit]
        ],
    }
