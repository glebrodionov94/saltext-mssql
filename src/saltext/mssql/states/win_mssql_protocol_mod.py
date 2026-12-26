"""Idempotent states for local SQL Server network protocols."""
from __future__ import annotations
__virtualname__ = "win_mssql_protocol"

def __virtual__():
    if "win_mssql_windows.protocol_info" not in __salt__:
        return False, "The win_mssql_windows execution module is not available"
    return __virtualname__

def managed(protocol, enabled, instance_name="MSSQLSERVER"):
    ret = {"name": protocol, "result": True, "changes": {}, "comment": ""}
    try:
        current = __salt__["win_mssql_windows.protocol_info"](instance_name)
        if not current.get("result"):
            ret.update(result=False, comment=current.get("error", "Unable to inspect SQL protocols"))
            return ret
        if protocol not in current.get("protocols", {}):
            ret.update(result=False, comment=f"Unknown SQL Server protocol {protocol!r}")
            return ret
        old = bool(current["protocols"][protocol]["enabled"])
        desired = bool(enabled)
        if old == desired:
            ret["comment"] = f"SQL Server protocol {protocol!r} is already in the desired state"
            return ret
        changes = {"enabled": {"old": old, "new": desired}, "restart_required": True}
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment=f"Protocol {protocol!r} would be updated")
            return ret
        result = __salt__["win_mssql_windows.set_protocol"](
            protocol, desired, instance_name=instance_name, confirm=True
        )
        if not result.get("result"):
            ret.update(result=False, comment=result.get("error", "Protocol update failed"))
            return ret
        ret.update(changes=changes, comment="Protocol registry updated; SQL Server restart required")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret
