"""Manage a SQL Agent backup schedule without starting jobs."""

from saltext.mssql.utils._agent_state import apply_agent_state as _apply

__virtualname__ = "win_mssql_backup_schedule"
_PROVIDER = "win_mssql_backup_policy.manage_schedule"


def __virtual__():
    if _PROVIDER not in __salt__:
        return False, "Backup policy provider unavailable"
    return __virtualname__


def managed(name, settings, instance_name="MSSQLSERVER"):
    """
    Preview drift in test mode; do nothing when the schedule matches.

    .. code-block:: yaml

        night:
          win_mssql_backup_schedule.managed:
            - settings:
                frequency: daily
                start_time: "02:00:00"
    """
    return _apply(
        name, __salt__[_PROVIDER], __opts__, "present", name=name,
        settings=settings,
        instance_name=instance_name,
    )


def absent(name, instance_name="MSSQLSERVER", allow_drop=False):
    """
    Remove only an owned schedule. Preview in test mode; absent is a no-op.

    .. code-block:: yaml

        night:
          win_mssql_backup_schedule.absent:
            - allow_drop: true
    """
    return _apply(name, __salt__[_PROVIDER], __opts__, "absent", allow_drop=allow_drop,
                  name=name, instance_name=instance_name)
