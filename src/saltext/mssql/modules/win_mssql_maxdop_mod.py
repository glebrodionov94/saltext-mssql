"""Read-only MAXDOP inventory for local Windows SQL Server instances."""

from saltext.mssql.utils import _sizing
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_maxdop"
__load__ = ["info"]


def __virtual__():
    if not is_windows():
        return False, "win_mssql_maxdop requires a Windows Minion"
    return __virtualname__


def info(instance_name="MSSQLSERVER"):
    """Return configured and active MAXDOP, CPU and NUMA counts and automatic advice.

    ``settings.value`` is configured MAXDOP, not the recommendation.
    Reads one local standalone SQL Server 2019+ sizing snapshot. Requires
    access to sys.configurations and VIEW SERVER STATE (VIEW SERVER PERFORMANCE
    STATE on SQL Server 2022+). A failed or incomplete sizing plan, including
    refused memory sizing, means no recommendation, not a safe configuration.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_maxdop.info instance_name=MSSQLSERVER
    """
    try:
        plan = __salt__["win_mssql_sizing.plan"](instance_name=instance_name)
        expected = _sizing.verified(plan, instance_name, maxdop=True)
        evidence = expected["evidence"]
        recommended = expected["recommended"]["maxdop"]
    except Exception:
        return {
            "result": False,
            "recommended_maxdop": None,
            "error": (
                "Cannot verify MAXDOP advice; check instance support, DMV permissions "
                "and win_mssql_sizing.plan"
            ),
        }
    current = expected["current"]["maxdop"]
    return {
        "result": True,
        "instance_name": plan["instance_name"],
        "settings": {"value": current["value"]},
        "configured_maxdop": current["value"],
        "active_maxdop": current["value_in_use"],
        "recommended_maxdop": recommended,
        "cpu_count": evidence["cpu_count"],
        "scheduler_count": evidence["scheduler_count"],
        "online_schedulers": evidence["online_schedulers"],
        "online_node_count": evidence["online_node_count"],
        "affinity_type_desc": evidence["affinity_type_desc"],
        "nodes": evidence["nodes"],
    }
