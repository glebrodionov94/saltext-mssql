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
        options = {
            "min server memory (MB)": min_memory_mb,
            "max server memory (MB)": max_memory_mb,
        }
        current_values = {}
        for option in options:
            current = __salt__["win_mssql_configuration.option_info"](option, instance_name)
            if not current.get("result") or not current.get("exists"):
                ret.update(result=False, comment=current.get("error", f"Missing option {option!r}"))
                return ret
            current_values[option] = int(current["option"]["value"])

        desired_min = current_values["min server memory (MB)"] if min_memory_mb is None else int(min_memory_mb)
        desired_max = current_values["max server memory (MB)"] if max_memory_mb is None else int(max_memory_mb)
        if desired_min > desired_max:
            ret.update(result=False, comment="min_memory_mb cannot exceed max_memory_mb")
            return ret

        changes = {}
        for option, value in options.items():
            if value is None:
                continue
            old = current_values[option]
            new = int(value)
            if old != new:
                changes[option] = {"old": old, "new": new}

        if not changes:
            ret["comment"] = "SQL Server memory configuration is already in the desired state"
            return ret
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment="SQL Server memory settings would be updated")
            return ret

        # Avoid transient invalid configurations while changing both bounds.
        if desired_min > current_values["max server memory (MB)"]:
            order = ["max server memory (MB)", "min server memory (MB)"]
        elif desired_max < current_values["min server memory (MB)"]:
            order = ["min server memory (MB)", "max server memory (MB)"]
        else:
            order = ["min server memory (MB)", "max server memory (MB)"]

        for option in order:
            if option not in changes:
                continue
            result = __salt__["win_mssql_configuration.set_option"](
                option, changes[option]["new"], instance_name=instance_name, confirm=True
            )
            if not result.get("result"):
                ret.update(result=False, comment=result.get("error", f"Unable to set {option}"))
                return ret

        ret.update(changes=changes, comment="Updated SQL Server memory settings")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret
