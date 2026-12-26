"""Idempotent state for SQL Server sp_configure options."""
from __future__ import annotations
__virtualname__ = "win_mssql_configuration"

def __virtual__():
    if "win_mssql_configuration.option_info" not in __salt__:
        return False, "The win_mssql_configuration execution module is not available"
    return __virtualname__

def managed(name, value, instance_name="MSSQLSERVER"):
    ret = {"name": name, "result": True, "changes": {}, "comment": ""}
    try:
        current = __salt__["win_mssql_configuration.option_info"](name, instance_name)
        if not current.get("result") or not current.get("exists"):
            ret.update(result=False, comment=current.get("error", f"Unknown configuration option {name!r}"))
            return ret
        old = int(current["option"]["value"])
        desired = int(value)
        if old == desired:
            ret["comment"] = f"SQL Server option {name!r} is already configured"
            return ret
        changes = {"value": {"old": old, "new": desired}}
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment=f"SQL Server option {name!r} would be updated")
            return ret
        result = __salt__["win_mssql_configuration.set_option"](
            name, desired, instance_name=instance_name, confirm=True
        )
        if not result.get("result"):
            ret.update(result=False, comment=result.get("error", "Configuration update failed"))
            return ret
        ret.update(changes=changes)
        ret["comment"] = (
            f"Updated SQL Server option {name!r}; restart required"
            if result.get("pending_restart")
            else f"Updated SQL Server option {name!r}"
        )
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret
