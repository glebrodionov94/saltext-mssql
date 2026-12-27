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
    start_date=None,
    day=None,
    occurrence=None,
    subday=None,
    subday_interval=None,
    end_time=None,
):
    """Manage a local calendar schedule. Preview reports drift; repeats do nothing.

    .. code-block:: yaml

        Month end:
          win_mssql_agent_schedule.present:
            - frequency: monthly_relative
            - day: weekday
            - occurrence: last
            - start_time: "17:00:00"
    """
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
        start_date=start_date,
        day=day,
        occurrence=occurrence,
        subday=subday,
        subday_interval=subday_interval,
        end_time=end_time,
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
