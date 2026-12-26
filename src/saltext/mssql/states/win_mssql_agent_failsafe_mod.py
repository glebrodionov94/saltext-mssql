"""Manage local SQL Server Agent failsafe configuration."""

from saltext.mssql.utils._agent_state import apply_agent_state as _apply

__virtualname__ = "win_mssql_agent_failsafe"


def __virtual__():
    if "win_mssql_agent.manage_failsafe" not in __salt__:
        return False, "win_mssql_agent is unavailable"
    return __virtualname__


def managed(
    name,
    instance_name="MSSQLSERVER",
    ensure="present",
    notification_method=None,
    allow_replace=False,
    allow_drop=False,
):
    """Manage the named fail-safe assignment. Replacement requires allow_replace=True."""
    return _apply(
        name,
        __salt__["win_mssql_agent.manage_failsafe"],
        __opts__,
        ensure,
        name=name,
        instance_name=instance_name,
        notification_method=notification_method,
        allow_replace=allow_replace,
        allow_drop=allow_drop,
    )
