"""Idempotent state for SQL Server sp_configure options."""
from __future__ import annotations

from saltext.mssql.modules.win_mssql_configuration_mod import _plan

__virtualname__ = "win_mssql_configuration"


def __virtual__():
    if "win_mssql_configuration.option_info" not in __salt__:
        return False, "The win_mssql_configuration execution module is not available"
    return __virtualname__


def managed(name, value, instance_name="MSSQLSERVER"):
    """Manage an integer option under exclusive instance configuration access.

    Test mode previews without writes. An already configured value returns no
    changes; static differences report restart impact without restarting SQL.

    .. code-block:: yaml

        remote_access:
          win_mssql_configuration.managed:
            - name: remote access
            - value: 1
    """
    ret = {"name": name, "result": True, "changes": {}, "comment": ""}
    try:
        reader = __salt__["win_mssql_configuration.option_info"]
        current = reader(name, instance_name)
        if not current.get("result") or not current.get("exists"):
            error = current.get("error", f"Unknown configuration option {name!r}")
            ret.update(result=False, comment=error)
            return ret
        option = current["option"]
        desired, changes, _ = _plan(
            option, value, current.get("pending_options", {}), reader, instance_name
        )
        restart = not option["is_dynamic"] and option["value_in_use"] != desired
        suffix = "; restart required" if restart else ""
        if not changes:
            ret["comment"] = f"SQL Server option {name!r} is already configured{suffix}"
            return ret
        if __opts__.get("test"):
            ret.update(result=None, changes=changes,
                       comment=f"SQL Server option {name!r} would be updated{suffix}")
            return ret
        result = __salt__["win_mssql_configuration.set_option"](
            name, desired, instance_name=instance_name, confirm=True
        )
        ret["changes"] = result.get("changes", {})
        if not result.get("result"):
            ret.update(result=False, comment=result.get("error", "Configuration update failed"))
        elif ret["changes"]:
            ret["comment"] = f"Updated SQL Server option {name!r}"
        else:
            ret["comment"] = f"SQL Server option {name!r} is already configured"
        if result.get("pending_restart"):
            ret["comment"] += "; restart required"
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret
