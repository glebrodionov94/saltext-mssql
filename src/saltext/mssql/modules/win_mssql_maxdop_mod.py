"""MAXDOP management for local Windows SQL Server instances."""

from saltext.mssql.utils import _sizing, _operation
from saltext.mssql.utils import _configuration as _config
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_maxdop"
__load__ = ["info", "manage"]
_OPTION = "max degree of parallelism"


def __virtual__():
    if not is_windows():
        return False, "win_mssql_maxdop requires a Windows Minion"
    return __virtualname__


def info(instance_name="MSSQLSERVER"):
    """Return configured and active MAXDOP, CPU and NUMA counts and automatic advice.

    ``item.settings.value`` is configured MAXDOP only when active.
    Reads one local standalone SQL Server 2019+ sizing snapshot. Requires
    access to sys.configurations and VIEW SERVER STATE (VIEW SERVER PERFORMANCE
    STATE on SQL Server 2022+). A failed or incomplete sizing plan, including
    refused memory sizing, means no recommendation, not a safe configuration.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_maxdop.info instance_name=MSSQLSERVER
    """
    try:
        plan = __salt__["win_mssql_sizing.plan"](instance_name=instance_name)
        expected = _sizing.verified(plan, instance_name, maxdop=True)
        evidence = expected["evidence"]
        recommended = expected["recommended"]["maxdop"]
    except Exception:
        return {
            "result": False,
            "recommended_maxdop": None,
            "error": (
                "Cannot verify MAXDOP advice; check instance support, DMV permissions "
                "and win_mssql_sizing.plan"
            ),
        }
    current = expected["current"]["maxdop"]
    state = {key: evidence[key] for key in ("cpu_count", "scheduler_count", "online_schedulers",
                                              "online_node_count", "affinity_type_desc", "nodes")}
    state.update(configured_maxdop=current["value"], active_maxdop=current["value_in_use"])
    settings = {"value": current["value"]} if current["value"] == current["value_in_use"] else {}
    return {"result": True, "exists": True, "item": {
        "id": {}, "scope": {"instance_name": plan["instance_name"]}, "settings": settings,
        "state": state, "computed": {"recommended_maxdop": recommended},
    }}


def _reader(name, instance):
    return _config.option(__salt__["win_mssql_configuration.option_info"], name, instance)


def manage(settings, instance_name="MSSQLSERVER", confirm=False, test=False):
    """Plan or verify MAXDOP under exclusive access, without setting memory.

    Choose an integer value (0 resets), or dynamic_alloc=True for a verified
    local standalone 2019+ sizing recommendation. Apply requires confirm=True.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_maxdop.manage settings='{"value": 4}' test=True
    """
    stage = "validate"
    try:
        _config.guard(instance_name, test, confirm)
        if not isinstance(settings, dict) or settings.keys() - {"value", "dynamic_alloc"}:
            raise _config.Refusal("Invalid MAXDOP settings")
        dynamic = settings.get("dynamic_alloc", False)
        if type(dynamic) is not bool or dynamic == ("value" in settings):
            raise _config.Refusal("Specify either value or dynamic_alloc=True")
        if dynamic:
            stage = "sizing"
            plan = __salt__["win_mssql_sizing.plan"](instance_name=instance_name)
            expected = _sizing.verified(plan, instance_name, maxdop=True)
            value = expected["recommended"]["maxdop"]
        else:
            value = _config.integer(settings["value"])
        stage = "preflight"
        option, desired, delta, _ = _config.read_plan(_OPTION, value, instance_name, _reader)
        if not option["is_dynamic"] or (dynamic and (
            option["value"] != option["value_in_use"]
            or any(option[key] != old for key, old in expected["current"]["maxdop"].items())
        )):
            raise _config.Refusal("MAXDOP changed or is not active; inspect before retrying")
        if not delta:
            return _operation.outcome("noop", "MAXDOP is already in the desired state")
        if test:
            return _operation.outcome("planned", "MAXDOP would be updated", delta)
        stage = "apply"
        result = __salt__["win_mssql_configuration.set_option"](
            _OPTION, desired, instance_name=instance_name, confirm=True
        )
        delta = _config.verified_delta(result, _OPTION, desired)
        if result.get("result") is not True:
            if result.get("is_dynamic") is not True or "value" not in delta:
                delta = {}
            message = "MAXDOP update failed; inspect configuration before retrying"
            manual = result.get("manual_intervention_required") is True
            if manual:
                message += "; manual intervention required: inspect show advanced options"
            status = "uncertain" if result.get("status") == "uncertain" else ("partial" if delta else "failed")
            return _operation.outcome(status, message, delta, stage=stage, code="option_failed",
                                      manual_intervention_required=manual)
        stage = "readback"
        current = _config.read(_OPTION, instance_name, _reader)
        if current["value"] != desired or current["value_in_use"] != desired:
            raise _config.Refusal("Cannot verify configured and active MAXDOP")
        return _operation.outcome("applied" if delta else "noop", "Verified MAXDOP", delta)
    except Exception as exc:
        message = str(exc) if isinstance(exc, _config.Refusal) else "Cannot verify MAXDOP configuration"
        status = "uncertain" if stage in ("apply", "readback") else "failed"
        return _operation.outcome(status, message, stage=stage, code="maxdop_failed")
