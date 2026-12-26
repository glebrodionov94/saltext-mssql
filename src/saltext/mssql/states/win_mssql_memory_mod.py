"""Idempotent state for SQL Server min/max server memory."""
from __future__ import annotations
__virtualname__ = "win_mssql_memory"

def __virtual__():
    if "win_mssql_configuration.option_info" not in __salt__:
        return False, "The win_mssql_configuration execution module is not available"
    return __virtualname__

def managed(min_memory_mb=None, max_memory_mb=None, instance_name="MSSQLSERVER"):
    ret = {"name": instance_name, "result": True, "changes": {}, "comment": ""}
    try:
        desired = {
            "min server memory (MB)": min_memory_mb,
            "max server memory (MB)": max_memory_mb,
        }
        changes = {}
        for option, value in desired.items():
            if value is None:
                continue
            current = __salt__["win_mssql_configuration.option_info"](option, instance_name)
            if not current.get("result") or not current.get("exists"):
                ret.update(result=False, comment=current.get("error", f"Missing option {option!r}"))
                return ret
            old = int(current["option"]["value"])
            new = int(value)
            if old != new:
                changes[option] = {"old": old, "new": new}
        if not changes:
            ret["comment"] = "SQL Server memory configuration is already in the desired state"
            return ret
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment="SQL Server memory settings would be updated")
            return ret
        for option, change in changes.items():
            result = __salt__["win_mssql_configuration.set_option"](
                option, change["new"], instance_name=instance_name, confirm=True
            )
            if not result.get("result"):
                ret.update(result=False, comment=result.get("error", f"Unable to set {option}"))
                return ret
        ret.update(changes=changes, comment="Updated SQL Server memory settings")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret
