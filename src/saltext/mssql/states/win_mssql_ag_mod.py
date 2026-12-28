"""Manage a WSFC group and its local primary replica."""

from saltext.mssql.utils import _ha
from saltext.mssql.utils._ha_state import apply as _apply

__virtualname__ = "win_mssql_ag"


def __virtual__():
    if "win_mssql_ha.manage" not in __salt__:
        return False, "win_mssql_ha is unavailable"
    return __virtualname__


def present(
    name,
    instance_name="MSSQLSERVER",
    endpoint_url=None,
    availability_mode=None,
    failover_mode=None,
    seeding_mode=None,
    backup_priority=None,
    basic=None,
    backup_preference=None,
    failure_condition_level=None,
    health_check_timeout=None,
):
    """Manage a WSFC group and its local primary replica."""
    return _apply(
        name,
        __salt__,
        __opts__,
        "group",
        instance_name,
        "present",
        endpoint_url=endpoint_url,
        availability_mode=availability_mode,
        failover_mode=failover_mode,
        seeding_mode=seeding_mode,
        backup_priority=backup_priority,
        basic=basic,
        backup_preference=backup_preference,
        failure_condition_level=failure_condition_level,
        health_check_timeout=health_check_timeout,
    )


def absent(name, instance_name="MSSQLSERVER", allow_drop=False):
    """Remove only with allow_drop=True."""
    return _apply(
        name,
        __salt__,
        __opts__,
        "group",
        instance_name,
        "absent",
        allow_drop=allow_drop,
    )


def joined(name, instance_name="MSSQLSERVER"):
    """Join on this secondary after preparation on the primary."""
    return _apply(
        name,
        __salt__,
        __opts__,
        "group",
        instance_name,
        "joined",
    )


def ready(name, instance_name="MSSQLSERVER", role=None, retry_count=30, retry_interval=5):
    """Wait for WSFC visibility or a local role. Preview performs just one read."""
    preview = __opts__.get("test", False)
    ret = {"name": name, "result": False, "changes": {}, "comment": ""}
    try:
        if type(preview) is not bool:
            raise ValueError
        _ha.number(retry_count, "retry_count", 1, 3600)
        status = __salt__["win_mssql.wait_for_ag"](
            name,
            instance_name=instance_name,
            role=role,
            retry_count=1 if preview else retry_count,
            retry_interval=retry_interval,
        )
        if status["result"]:
            ret.update(result=True, comment="Availability group is ready")
        elif preview and status.get("attempts"):
            ret.update(result=None, comment="Would wait for availability group")
        else:
            ret["comment"] = status["error"]
    except Exception:
        ret["comment"] = "Local SQL Server operation failed; check the target before retrying"
    return ret
