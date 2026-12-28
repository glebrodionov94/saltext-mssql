"""Idempotent state for SQL Server MAXDOP."""
from __future__ import annotations

from saltext.mssql.utils import _configuration as _config
from saltext.mssql.utils import _sizing

__virtualname__ = "win_mssql_maxdop"
_OPTION = "max degree of parallelism"


def __virtual__():
    if "win_mssql_configuration.option_info" not in __salt__:
        return False, "The win_mssql_configuration execution module is not available"
    return __virtualname__


def _automatic(instance_name):
    """Check the provider's automatic recommendation against its own snapshot."""
    try:
        plan = __salt__["win_mssql_sizing.plan"](instance_name=instance_name)
        expected = _sizing.verified(plan, instance_name, maxdop=True)
        return expected["recommended"]["maxdop"], expected["current"]["maxdop"]
    except Exception:
        raise ValueError("Unsupported instance or unsafe automatic MAXDOP plan") from None


def absent(name, instance_name="MSSQLSERVER"):
    """Reset MAXDOP to zero. Preview never writes; an active zero is a no-op.

    .. code-block:: yaml

        reset_parallelism:
          win_mssql_maxdop.absent:
            - instance_name: REPORTS
    """
    return managed(0, instance_name, name)


def managed(value=None, instance_name="MSSQLSERVER", name=None, dynamic_alloc=False):
    """Manage MAXDOP under exclusive instance configuration access.

    Specify either an explicit ``value`` or ``dynamic_alloc: true``. Dynamic
    mode uses only the MAXDOP recommendation from ``win_mssql_sizing.plan``
    for a supported SQL Server 2019+ local standalone instance. It never sets memory options.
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
        preview = __opts__.get("test", False)
        if type(preview) is not bool or type(dynamic_alloc) is not bool:
            raise ValueError("test and dynamic_alloc must be booleans")
        if dynamic_alloc != (value is None):
            raise ValueError("Specify either value or dynamic_alloc=True")
        if dynamic_alloc:
            value, snapshot = _automatic(instance_name)
        reader = __salt__["win_mssql_configuration.option_info"]
        option, desired, delta, _ = _config.read_plan(_OPTION, value, instance_name, reader)
        if dynamic_alloc and (
            option["is_dynamic"] is not True
            or option["value"] != option["value_in_use"]
            or any(option[key] != old for key, old in snapshot.items())
        ):
            raise ValueError("MAXDOP changed or is not active; inspect before retrying")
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
        if preview:
            ret.update(result=None, changes=changes, comment="MAXDOP would be updated")
            return ret
        result = __salt__["win_mssql_configuration.set_option"](
            _OPTION, desired, instance_name=instance_name, confirm=True
        )
        delta = _config.verified_delta(result, _OPTION, desired)
        if result.get("result") is not True:
            if delta and result.get("is_dynamic") is True and "value" in delta:
                ret["changes"] = {"max_degree_of_parallelism": delta["value"]}
            comment = "MAXDOP update failed; inspect configuration before retrying"
            if result.get("manual_intervention_required") is True:
                ret["manual_intervention_required"] = True
                comment += "; manual intervention required: inspect show advanced options"
            ret.update(result=False, comment=comment)
            return ret
        current = _config.read(_OPTION, instance_name, reader)
        if current["value"] != desired or current["value_in_use"] != desired:
            ret.update(result=False, comment="Cannot verify configured and active MAXDOP")
            return ret
        if delta:
            ret["changes"] = {"max_degree_of_parallelism": delta["value"]}
            ret["comment"] = "Updated MAXDOP"
        else:
            ret["comment"] = "MAXDOP is already in the desired state"
        return ret
    except Exception:
        ret.update(result=False, comment="Cannot manage MAXDOP; inspect configuration")
        return ret
