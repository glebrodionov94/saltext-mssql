"""Manage a replica definition on the primary. Join separately on the secondary."""

from saltext.mssql.utils._ha_state import apply as _apply

__virtualname__ = "win_mssql_ag_replica"


def __virtual__():
    if "win_mssql_ha.manage" not in __salt__:
        return False, "win_mssql_ha is unavailable"
    return __virtualname__


def present(
    name,
    group,
    instance_name="MSSQLSERVER",
    endpoint_url=None,
    availability_mode=None,
    failover_mode=None,
    seeding_mode=None,
    backup_priority=None,
):
    """Manage a replica definition on the primary. Join separately on the secondary."""
    return _apply(
        name,
        __salt__,
        __opts__,
        "replica",
        instance_name,
        "present",
        group=group,
        endpoint_url=endpoint_url,
        availability_mode=availability_mode,
        failover_mode=failover_mode,
        seeding_mode=seeding_mode,
        backup_priority=backup_priority,
    )


def absent(name, group, instance_name="MSSQLSERVER", allow_drop=False):
    """Remove only with allow_drop=True."""
    return _apply(
        name,
        __salt__,
        __opts__,
        "replica",
        instance_name,
        "absent",
        group=group,
        allow_drop=allow_drop,
    )
