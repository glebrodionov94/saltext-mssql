"""Manage a WSFC group and its local primary replica."""

from saltext.mssql.utils import _ha
from saltext.mssql.utils._ha_state import apply as _apply

__virtualname__ = "win_mssql_ag"


def __virtual__():
    if "win_mssql_ha.manage" not in __salt__:
        return False, "win_mssql_ha is unavailable"
    return __virtualname__


def present(name, instance_name="MSSQLSERVER", settings={}):
    """Manage the group using item.settings. Preview reports drift; a match does not write."""
    return _apply(name, __salt__, __opts__, "group", instance_name, "present",
                  settings=settings)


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
        if status["result"] is True:
            ret.update(result=True, comment="Availability group is ready")
        elif preview and status["result"] is False and status.get("attempts") == 1:
            ret.update(result=None, changes={"wait": {"old": False, "new": True}},
                       comment="Would wait for availability group")
        else:
            ret["comment"] = status["error"]
    except Exception:
        ret["comment"] = "Local SQL Server operation failed; check the target before retrying"
    return ret
