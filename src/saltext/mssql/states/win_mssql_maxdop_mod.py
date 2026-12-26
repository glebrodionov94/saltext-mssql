"""Idempotent state for SQL Server MAXDOP."""
from __future__ import annotations
__virtualname__ = "win_mssql_maxdop"

def __virtual__():
    if "win_mssql_configuration.option_info" not in __salt__:
        return False, "The win_mssql_configuration execution module is not available"
    return __virtualname__

def managed(value, instance_name="MSSQLSERVER"):
    ret = {"name": instance_name, "result": True, "changes": {}, "comment": ""}
    try:
        value = int(value)
        current = __salt__["win_mssql_configuration.option_info"](
            "max degree of parallelism", instance_name
        )
        if not current.get("result") or not current.get("exists"):
            ret.update(result=False, comment=current.get("error", "MAXDOP option is unavailable"))
            return ret
        old = int(current["option"]["value"])
        if old == value:
            ret["comment"] = "MAXDOP is already in the desired state"
            return ret
        changes = {"max_degree_of_parallelism": {"old": old, "new": value}}
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment="MAXDOP would be updated")
            return ret
        result = __salt__["win_mssql_configuration.set_option"](
            "max degree of parallelism", value, instance_name=instance_name, confirm=True
        )
        if not result.get("result"):
            ret.update(result=False, comment=result.get("error", "MAXDOP update failed"))
            return ret
        ret.update(changes=changes, comment="Updated MAXDOP")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret
