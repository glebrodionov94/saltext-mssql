"""Manage local SQL Server Agent schedule configuration."""

from saltext.mssql.utils._agent_state import apply_agent_state as _apply

__virtualname__ = "win_mssql_agent_schedule"


def __virtual__():
    if "win_mssql_agent.manage_schedule" not in __salt__:
        return False, "win_mssql_agent is unavailable"
    return __virtualname__


def present(
    name,
    instance_name="MSSQLSERVER",
    frequency=None,
    start_time=None,
    every=None,
    weekdays=None,
    enabled=None,
    allow_shared_update=False,
):
    """Manage a daily or weekly schedule at a local HH:MM:SS time."""
    return _apply(
        name,
        __salt__["win_mssql_agent.manage_schedule"],
        __opts__,
        "present",
        name=name,
        instance_name=instance_name,
        frequency=frequency,
        start_time=start_time,
        every=every,
        weekdays=weekdays,
        enabled=enabled,
        allow_shared_update=allow_shared_update,
    )


def absent(name, instance_name="MSSQLSERVER", allow_drop=False):
    """Delete an unused schedule. Attached schedules must be detached first."""
    return _apply(
        name,
        __salt__["win_mssql_agent.manage_schedule"],
        __opts__,
        "absent",
        name=name,
        instance_name=instance_name,
        allow_drop=allow_drop,
    )


def attached(name, job_name, instance_name="MSSQLSERVER"):
    """Attach an existing schedule to one local job."""
    return _apply(
        name,
        __salt__["win_mssql_agent.manage_attachment"],
        __opts__,
        "present",
        name=name,
        job_name=job_name,
        instance_name=instance_name,
    )


def detached(name, job_name, instance_name="MSSQLSERVER", allow_drop=False):
    """Detach a schedule from one job and retain the schedule."""
    return _apply(
        name,
        __salt__["win_mssql_agent.manage_attachment"],
        __opts__,
        "absent",
        name=name,
        job_name=job_name,
        instance_name=instance_name,
        allow_drop=allow_drop,
    )
