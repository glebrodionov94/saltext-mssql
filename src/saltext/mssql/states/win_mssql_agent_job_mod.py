"""Manage local SQL Server Agent job configuration."""

from saltext.mssql.utils._agent_state import apply_agent_state as _apply

__virtualname__ = "win_mssql_agent_job"


def __virtual__():
    if "win_mssql_agent.manage_job" not in __salt__:
        return False, "win_mssql_agent is unavailable"
    return __virtualname__


def present(name, instance_name="MSSQLSERVER", enabled=None, description=None):
    """Manage a local job. New jobs default to disabled."""
    return _apply(
        name,
        __salt__["win_mssql_agent.manage_job"],
        __opts__,
        "present",
        name=name,
        instance_name=instance_name,
        enabled=enabled,
        description=description,
    )


def absent(name, instance_name="MSSQLSERVER", allow_drop=False):
    """Delete the job and its steps, retaining schedules and job history."""
    return _apply(
        name,
        __salt__["win_mssql_agent.manage_job"],
        __opts__,
        "absent",
        name=name,
        instance_name=instance_name,
        allow_drop=allow_drop,
    )


def step_present(
    name,
    job_name,
    instance_name="MSSQLSERVER",
    command=None,
    database_name=None,
    retry_attempts=None,
    retry_interval=None,
    on_success_action=None,
    on_fail_action=None,
):
    """Manage a named T-SQL step. New steps are appended to the job."""
    return _apply(
        name,
        __salt__["win_mssql_agent.manage_step"],
        __opts__,
        "present",
        name=name,
        job_name=job_name,
        instance_name=instance_name,
        command=command,
        database_name=database_name,
        retry_attempts=retry_attempts,
        retry_interval=retry_interval,
        on_success_action=on_success_action,
        on_fail_action=on_fail_action,
    )


def step_absent(name, job_name, instance_name="MSSQLSERVER", allow_drop=False):
    """Remove a named T-SQL step. SQL Agent may renumber subsequent steps."""
    return _apply(
        name,
        __salt__["win_mssql_agent.manage_step"],
        __opts__,
        "absent",
        name=name,
        job_name=job_name,
        instance_name=instance_name,
        allow_drop=allow_drop,
    )
