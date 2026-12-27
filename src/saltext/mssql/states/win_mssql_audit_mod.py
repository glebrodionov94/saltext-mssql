"""Local SQL Server Audit states."""

from saltext.mssql.utils._instance_state import apply as _apply

__virtualname__ = "win_mssql_audit"
_FUNCTION = "win_mssql_audit.manage"


def __virtual__():
    if _FUNCTION not in __salt__:
        return False, f"{_FUNCTION} unavailable"
    return __virtualname__


def present(name, scope="audit", instance_name="MSSQLSERVER", database=None, target=None,
            actions=None, enabled=True, allow_change=False):
    """
    Create if missing, preserving existing settings.
    No changes when satisfied; test mode previews without writes.

    .. code-block:: yaml

        Trail:
          win_mssql_audit.present:
            - target: C:/Logs
    """
    return _apply(name, __salt__[_FUNCTION], __opts__, name=name, scope=scope,
                  instance_name=instance_name, database=database, ensure="present", target=target, actions=actions,
                  enabled=enabled, allow_change=allow_change)


def managed(name, scope="audit", instance_name="MSSQLSERVER", database=None, target=None,
            actions=None, enabled=True, allow_change=False,
            add_groups=None, remove_groups=None, allow_remove=False):
    """
    Reconcile destination, groups and enabled state. Instead of actions, use
    add_groups or remove_groups on an existing disabled specification with
    enabled=False and its current FILE target. Removing groups requires
    allow_remove=True. Unlisted groups and the binding are preserved.
    No changes when satisfied; test mode previews without writes.

    .. code-block:: yaml

        LoginEvents:
          win_mssql_audit.managed:
            - scope: server
            - target: Trail
            - enabled: false
            - add_groups: [LOGOUT_GROUP]
    """
    return _apply(name, __salt__[_FUNCTION], __opts__, name=name, scope=scope,
                  instance_name=instance_name, database=database, ensure="managed", target=target, actions=actions,
                  enabled=enabled, allow_change=allow_change, add_groups=add_groups,
                  remove_groups=remove_groups, allow_remove=allow_remove)


def absent(name, scope="audit", instance_name="MSSQLSERVER", database=None, allow_drop=False):
    """
    Remove only the named resource with explicit consent.
    No changes when satisfied; test mode previews without writes.

    .. code-block:: yaml

        Trail:
          win_mssql_audit.absent:
            - allow_drop: true
    """
    return _apply(name, __salt__[_FUNCTION], __opts__, name=name, scope=scope,
                  instance_name=instance_name, database=database, ensure="absent", allow_drop=allow_drop)
