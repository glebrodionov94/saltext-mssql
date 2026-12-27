"""Idempotent state for SQL Server MAXDOP."""
from __future__ import annotations

from saltext.mssql.modules.win_mssql_configuration_mod import _plan, _read

__virtualname__ = "win_mssql_maxdop"
_OPTION = "max degree of parallelism"


def __virtual__():
    if "win_mssql_configuration.option_info" not in __salt__:
        return False, "The win_mssql_configuration execution module is not available"
    return __virtualname__


def managed(value, instance_name="MSSQLSERVER", name=None):
    """Manage explicit MAXDOP under exclusive instance configuration access.

    ``name`` labels the state; ``instance_name`` selects the instance. Use 0
    to reset MAXDOP. Test mode previews without writes. Matching configured
    and active values return success with no changes.

    .. code-block:: yaml

        limit_parallelism:
          win_mssql_maxdop.managed:
            - value: 4
            - instance_name: REPORTS
    """
    label = instance_name if name is None else name
    ret = {"name": label, "result": True, "changes": {}, "comment": ""}
    try:
        reader = __salt__["win_mssql_configuration.option_info"]
        option = _read(_OPTION, instance_name, reader)
        desired, delta, _ = _plan(
            option, value, option["pending_options"], reader, instance_name
        )
    except ValueError as exc:
        ret.update(result=False, comment=str(exc))
        return ret
    except Exception:
        ret.update(result=False, comment="Cannot inspect MAXDOP configuration")
        return ret
    try:
        if not delta:
            ret["comment"] = "MAXDOP is already in the desired state"
            return ret
        changes = {"max_degree_of_parallelism": delta["value"]}
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment="MAXDOP would be updated")
            return ret
        result = __salt__["win_mssql_configuration.set_option"](
            _OPTION, desired, instance_name=instance_name, confirm=True
        )
        if result.get("result") is not True:
            comment = "MAXDOP update failed; inspect configuration before retrying"
            if result.get("manual_intervention_required"):
                comment += "; manual intervention required: inspect show advanced options"
            ret.update(result=False, comment=comment)
            return ret
        current = _read(_OPTION, instance_name, reader)
        if current["value"] != desired or current["value_in_use"] != desired:
            ret.update(result=False, comment="Cannot verify configured and active MAXDOP")
            return ret
        if result["changes"]:
            ret["changes"] = {"max_degree_of_parallelism": result["changes"]["value"]}
            ret["comment"] = "Updated MAXDOP"
        else:
            ret["comment"] = "MAXDOP is already in the desired state"
        return ret
    except Exception:
        ret.update(result=False, comment="Cannot manage MAXDOP; inspect configuration")
        return ret
