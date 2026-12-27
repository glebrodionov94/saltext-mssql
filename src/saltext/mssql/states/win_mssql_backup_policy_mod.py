"""Manage a SQL Agent backup policy without starting jobs."""

from saltext.mssql.utils._agent_state import apply_agent_state as _apply

__virtualname__ = "win_mssql_backup_policy"
_PROVIDER = "win_mssql_backup_policy.manage"


def __virtual__():
    if _PROVIDER not in __salt__:
        return False, "Backup policy provider unavailable"
    return __virtualname__


def managed(
    name,
    database=None,
    destination=None,
    backup_type="full",
    copy_only=False,
    enabled=False,
    instance_name="MSSQLSERVER",
):
    """
    Preview drift in test mode; do nothing when the policy matches.

    .. code-block:: yaml

        night:
          win_mssql_backup_policy.managed:
            - database: App
            - destination: 'D:\\backup\\App'
    """
    return _apply(
        name, __salt__[_PROVIDER], __opts__, "present", name=name,
        database=database,
        destination=destination,
        backup_type=backup_type,
        copy_only=copy_only,
        enabled=enabled,
        instance_name=instance_name,
    )


def absent(name, instance_name="MSSQLSERVER", allow_drop=False):
    """
    Remove only an owned policy. Preview in test mode; absent is a no-op.

    .. code-block:: yaml

        night:
          win_mssql_backup_policy.absent:
            - allow_drop: true
    """
    return _apply(name, __salt__[_PROVIDER], __opts__, "absent", allow_drop=allow_drop,
                  name=name, instance_name=instance_name)
