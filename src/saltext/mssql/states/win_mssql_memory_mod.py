"""Idempotent state for SQL Server min/max server memory."""
from __future__ import annotations

from saltext.mssql.modules.win_mssql_configuration_mod import _plan, _read

__virtualname__ = "win_mssql_memory"
_MIN = "min server memory (MB)"
_MAX = "max server memory (MB)"


def __virtual__():
    if "win_mssql_configuration.option_info" not in __salt__:
        return False, "The win_mssql_configuration execution module is not available"
    return __virtualname__


def managed(min_memory_mb=None, max_memory_mb=None, instance_name="MSSQLSERVER", name=None):
    """Manage explicit memory limits in MB under exclusive configuration access.

    ``name`` labels the state; only ``instance_name`` selects the instance.
    Omitted limits are preserved. Test mode previews changes without writes;
    matching limits return no changes. Writes are separate, not atomic.

    .. code-block:: yaml

        memory_budget:
          win_mssql_memory.managed:
            - instance_name: MSSQLSERVER
            - min_memory_mb: 1024
            - max_memory_mb: 12288
    """
    label = instance_name if name is None else name
    ret = {"name": label, "result": True, "changes": {}, "comment": ""}
    try:
        reader = __salt__["win_mssql_configuration.option_info"]
        rows = {key: _read(key, instance_name, reader) for key in (_MIN, _MAX)}
        current_max = rows[_MAX]["value"]
        # A configured zero can represent the unlimited SQL Server default.
        if current_max == 0 and rows[_MAX]["value_in_use"] == 2147483647:
            current_max = rows[_MAX]["value_in_use"]
        desired = {_MIN: rows[_MIN]["value"], _MAX: current_max}
        changes = {}
        for key, value in ((_MIN, min_memory_mb), (_MAX, max_memory_mb)):
            if value is None:
                continue
            row = rows[key]
            desired[key], delta, _ = _plan(row, value, row["pending_options"], reader, instance_name)
            if delta:
                changes[key] = delta["value"]

        if max_memory_mb is not None and desired[_MAX] <= 0:
            raise ValueError("max_memory_mb must be positive")
        if desired[_MIN] > desired[_MAX]:
            raise ValueError("min_memory_mb cannot exceed max_memory_mb")
        if not changes:
            ret["comment"] = "SQL Server memory configuration is already in the desired state"
            return ret
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment="SQL Server memory settings would be updated")
            return ret

        # Lower the minimum first unless it would exceed the old maximum.
        order = (_MAX, _MIN) if desired[_MIN] > current_max else (_MIN, _MAX)
        for key in order:
            if key not in changes:
                continue
            result = __salt__["win_mssql_configuration.set_option"](
                key, desired[key], instance_name=instance_name, confirm=True
            )
            if result.get("result") is not True:
                ret.update(result=False, comment=result.get("error", f"Unable to set {key}"))
                return ret
            if result["changes"]:
                ret["changes"][key] = result["changes"]["value"]

        ret["comment"] = "Updated SQL Server memory settings"
    except ValueError as exc:
        ret.update(result=False, comment=str(exc))
    except Exception:
        ret.update(result=False, comment="Cannot reconcile SQL Server memory settings")
    return ret
