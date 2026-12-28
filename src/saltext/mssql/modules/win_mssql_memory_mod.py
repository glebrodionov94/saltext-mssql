"""Read SQL Server memory settings and current memory use."""

from contextlib import closing as _closing

from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows
from saltext.mssql.utils._sql import execute_query

__virtualname__ = "win_mssql_memory"


def __virtual__():
    if not is_windows():
        return False, "win_mssql_memory is supported only on Windows Minions"
    return __virtualname__


_MEMORY_SQL = """
    SELECT CONVERT(bigint, mn.value) AS min_server_memory_configured_mb,
           CONVERT(bigint, mn.value_in_use) AS min_server_memory_active_mb,
           CONVERT(bigint, mx.value) AS max_server_memory_configured_mb,
           CONVERT(bigint, mx.value_in_use) AS max_server_memory_active_mb,
           s.total_physical_memory_kb, s.available_physical_memory_kb,
           p.physical_memory_in_use_kb, p.locked_page_allocations_kb,
           p.large_page_allocations_kb,
           i.committed_kb AS total_server_memory_kb,
           i.committed_target_kb AS target_server_memory_kb,
           s.system_high_memory_signal_state, s.system_low_memory_signal_state,
           p.process_physical_memory_low, p.process_virtual_memory_low
    FROM sys.dm_os_sys_memory AS s
    CROSS JOIN sys.dm_os_process_memory AS p
    CROSS JOIN sys.dm_os_sys_info AS i
    CROSS JOIN sys.configurations AS mn
    CROSS JOIN sys.configurations AS mx
    WHERE mn.name = N'min server memory (MB)' AND mx.name = N'max server memory (MB)'
"""

_SIZES = (
    "min_server_memory_configured_mb",
    "min_server_memory_active_mb",
    "max_server_memory_configured_mb",
    "max_server_memory_active_mb",
    "total_physical_memory_kb",
    "available_physical_memory_kb",
    "physical_memory_in_use_kb",
    "locked_page_allocations_kb",
    "large_page_allocations_kb",
    "total_server_memory_kb",
    "target_server_memory_kb",
)
_FLAGS = (
    "system_high_memory_signal_state",
    "system_low_memory_signal_state",
    "process_physical_memory_low",
    "process_virtual_memory_low",
)


def info(instance_name="MSSQLSERVER"):
    """Return a read-only memory snapshot for one local SQL Server instance.

    On success, ``memory`` contains configured and active limits in MB, OS,
    process and server measurements in KB and boolean memory signals.
    Stable limits also return ``settings`` for memory.managed, normalizing
    a proven unlimited maximum to 2147483647 without changing the raw row.
    Requires VIEW SERVER STATE on SQL Server 2019 or VIEW SERVER PERFORMANCE
    STATE on SQL Server 2022 and later. Read failures return ``result: False``
    and a sanitized error instead of partial measurements.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_memory.info instance_name=MSSQLSERVER
    """
    try:
        with _closing(connect(instance_name, __pillar__, 5, "master")) as conn:
            (row,) = execute_query(conn, _MEMORY_SQL)["rows"]
        if row.keys() != set(_SIZES + _FLAGS):
            raise ValueError("Unexpected memory fields")
        if any(type(row[key]) is not int or row[key] < 0 for key in _SIZES):
            raise ValueError("Invalid memory size")
        for key in _FLAGS:
            if type(row[key]) not in (int, bool) or row[key] not in (0, 1):
                raise ValueError("Invalid memory signal")
            row[key] = bool(row[key])
        result = {"result": True, "memory": row}
        low, low_active, high, high_active = (row[k] for k in _SIZES[:4])
        if high == 0 and high_active == 2147483647:
            high = high_active
        if (low == low_active or (low, low_active) == (0, 16)) and low <= high == high_active and high > 0:
            result["settings"] = {"min_memory_mb": low, "max_memory_mb": high}
        return result
    except Exception:
        return {
            "result": False,
            "error": (
                "Cannot read SQL Server memory. Check connectivity and VIEW SERVER STATE "
                "(2019) or VIEW SERVER PERFORMANCE STATE (2022 and later)."
            ),
        }
