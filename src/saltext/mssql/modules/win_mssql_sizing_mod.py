"""Read-only sizing advice for a local Windows SQL Server instance."""

import platform

from saltext.mssql.utils import _sizing
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows
from saltext.mssql.utils._sql import execute_query

__virtualname__ = "win_mssql_sizing"
__load__ = ["plan"]

_HOST = """
    SELECT CONVERT(nvarchar(128), SERVERPROPERTY('ComputerNamePhysicalNetBIOS')) AS machine,
           COALESCE(CONVERT(nvarchar(128), SERVERPROPERTY('InstanceName')), N'MSSQLSERVER')
               AS instance_name,
           CONVERT(int, SERVERPROPERTY('ProductMajorVersion')) AS major_version,
           CONVERT(nvarchar(128), SERVERPROPERTY('Edition')) AS edition,
           CONVERT(int, SERVERPROPERTY('IsClustered')) AS is_clustered,
           cpu_count, scheduler_count, affinity_type_desc,
           max_workers_count, stack_size_in_bytes,
           (SELECT COUNT(*) FROM sys.dm_os_nodes
            WHERE online_scheduler_count > 0 AND node_state_desc NOT LIKE N'%DAC%')
               AS online_node_count,
           physical_memory_kb / 1024 AS physical_memory_mb
    FROM sys.dm_os_sys_info
"""
_NODES = """
    SELECT s.parent_node_id AS node_id, COUNT(*) AS schedulers, n.online_scheduler_count
    FROM sys.dm_os_schedulers AS s
    LEFT JOIN sys.dm_os_nodes AS n ON n.node_id = s.parent_node_id
    WHERE s.status = N'VISIBLE ONLINE' AND s.is_online = 1
    GROUP BY s.parent_node_id, n.online_scheduler_count
    ORDER BY s.parent_node_id
"""
_OPTIONS = """
    SELECT name, CONVERT(bigint, value) AS value, CONVERT(bigint, value_in_use) AS value_in_use,
           CONVERT(bigint, minimum) AS minimum, CONVERT(bigint, maximum) AS maximum
    FROM sys.configurations
    WHERE name IN (
        N'max degree of parallelism', N'min server memory (MB)', N'max server memory (MB)'
    )
"""


def __virtual__():
    if not is_windows():
        return False, "win_mssql_sizing requires a Windows Minion"
    return __virtualname__


def _local_machine():
    return platform.node().split(".", 1)[0]


def _snapshot(instance_name):
    conn = connect(instance_name, __pillar__, 5, "master")
    try:
        conn.timeout = 15
        hosts = execute_query(conn, _HOST)["rows"]
        if (
            len(hosts) != 1
            or hosts[0]["machine"].casefold() != _local_machine().casefold()
            or hosts[0]["instance_name"].casefold() != instance_name.casefold()
        ):
            raise _sizing.Refusal("Cannot verify local SQL Server identity")
        _sizing.check_target(hosts[0])
        nodes = execute_query(conn, _NODES)["rows"]
        options = execute_query(conn, _OPTIONS)["rows"]
        return hosts[0], nodes, options
    finally:
        conn.close()


def plan(
    instance_name="MSSQLSERVER",
    maxdop=None,
    min_memory_mb=None,
    max_memory_mb=None,
    min_memory_percent=None,
    max_memory_percent=None,
):
    """Return sizing inputs, evidence, current values, recommendations and proposed changes.

    This is always a read-only preview. Omit MAXDOP and maximum memory for
    dynamic sizing using online NUMA schedulers and a single-instance memory
    estimate after worker stacks. An omitted minimum stays configured. Use
    integer MB or integer percent of physical memory per bound, never both.
    Check sources and warnings for explicit overrides. Unsupported targets
    identified by the host query return reason=unsupported. Failure returns
    result=False, empty changes and a sanitized error, not a partial plan.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_sizing.plan instance_name=MSSQLSERVER
        salt 'sql-lab' win_mssql_sizing.plan instance_name=MSSQLSERVER max_memory_percent=70
    """
    try:
        policy = _sizing.Policy(
            maxdop=maxdop,
            min_memory_mb=min_memory_mb,
            max_memory_mb=max_memory_mb,
            min_memory_percent=min_memory_percent,
            max_memory_percent=max_memory_percent,
        )
        host, nodes, options = _snapshot(instance_name)
        return {
            "result": True,
            "instance_name": host["instance_name"],
            **_sizing.plan(host, nodes, options, policy),
        }
    except _sizing.Unsupported as exc:
        return {"result": False, "reason": "unsupported", "changes": {}, "error": str(exc)}
    except _sizing.Refusal as exc:
        return {"result": False, "changes": {}, "error": str(exc)}
    except Exception:
        return {
            "result": False,
            "changes": {},
            "error": "Cannot read local sizing evidence; check instance, ODBC and DMV permissions",
        }
