"""Manage a single user database membership on the primary."""

from saltext.mssql.utils._ha_state import apply as _apply

__virtualname__ = "win_mssql_ag_database"


def __virtual__():
    if "win_mssql_ha.manage" not in __salt__:
        return False, "win_mssql_ha is unavailable"
    return __virtualname__


def present(name, group, instance_name="MSSQLSERVER"):
    """Manage a single user database membership on the primary."""
    return _apply(
        name,
        __salt__,
        __opts__,
        "database",
        instance_name,
        "present",
        group=group,
    )


def absent(name, group, instance_name="MSSQLSERVER", allow_drop=False):
    """Remove only with allow_drop=True."""
    return _apply(
        name,
        __salt__,
        __opts__,
        "database",
        instance_name,
        "absent",
        group=group,
        allow_drop=allow_drop,
    )


def joined(name, group, instance_name="MSSQLSERVER"):
    """Join on this secondary after preparation on the primary."""
    return _apply(
        name,
        __salt__,
        __opts__,
        "database",
        instance_name,
        "joined",
        group=group,
    )
