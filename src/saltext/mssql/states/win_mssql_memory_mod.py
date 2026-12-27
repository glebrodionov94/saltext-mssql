"""Idempotent state for SQL Server min/max server memory."""
from __future__ import annotations

from saltext.mssql.utils import _configuration as _config
from saltext.mssql.utils import _sizing

__virtualname__ = "win_mssql_memory"
_MIN = "min server memory (MB)"
_MAX = "max server memory (MB)"
_UNLIMITED = 2147483647


def __virtual__():
    if "win_mssql_configuration.option_info" not in __salt__:
        return False, "The win_mssql_configuration execution module is not available"
    return __virtualname__


def managed(
    min_memory_mb=None,
    max_memory_mb=None,
    instance_name="MSSQLSERVER",
    name=None,
    dynamic_alloc=False,
    min_memory_percent=None,
    max_memory_percent=None,
):
    """Manage standalone memory limits under exclusive configuration access.

    Choose MB or integer percent of physical memory per bound (minimum
    0-99, maximum 1-99). ``dynamic_alloc=True`` requests an automatic
    maximum instead of MB or percent. Calculated settings require a successful
    warning-free ``win_mssql_sizing.plan``; MAXDOP is never applied.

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
    return _reconcile(
        label, instance_name, min_memory_mb, max_memory_mb,
        dynamic=dynamic_alloc, low_pct=min_memory_percent, high_pct=max_memory_percent,
    )


def absent(name, instance_name="MSSQLSERVER"):
    """Restore configured defaults (0 and 2147483647 MB) under exclusive access.

    SQL Server's configured zero with an effective unlimited maximum also
    matches. Matching defaults are unchanged; test mode previews without writes.

    .. code-block:: yaml

        reset_memory:
          win_mssql_memory.absent:
            - instance_name: MSSQLSERVER
    """
    return _reconcile(name, instance_name, 0, _UNLIMITED, reset=True)


def _option_info(name, instance):
    info = __salt__["win_mssql_configuration.option_info"](name, instance)
    if info.get("exists") is not True or not isinstance(info.get("pending_options"), dict):
        raise ValueError(_config.READ_ERROR)
    return info


def _read(key, instance_name, reader):
    row = _config.read(key, instance_name, reader)
    if (
        row["name"] != key
        or row["is_dynamic"] is not True
        or row["is_advanced"] is not True
        or type(row["minimum"]) is not int
        or type(row["maximum"]) is not int
        or _config.pending_change(row)
    ):
        raise ValueError(f"Invalid or inactive SQL Server setting: {key}")
    if key == _MAX and row["value"] == 0 and row["value_in_use"] == _UNLIMITED:
        return row
    _config.validate_value(row, row["value"])
    return row


def _calculated(instance, rows, low, high, low_pct, high_pct, dynamic):
    inputs = {
        "min_memory_mb": None if low is None else _config.validate_value(rows[_MIN], low),
        "max_memory_mb": None if high is None else _config.validate_value(rows[_MAX], high),
        "min_memory_percent": low_pct,
        "max_memory_percent": high_pct,
    }
    _sizing.Policy(**inputs)
    try:
        plan = __salt__["win_mssql_sizing.plan"](instance_name=instance, **inputs)
    except Exception:
        raise ValueError("Cannot obtain SQL Server memory sizing plan") from None
    if plan.get("result") is not True:
        raise ValueError("SQL Server memory sizing failed or is unsupported")
    evidence = plan["evidence"]
    _sizing.check_target(evidence)
    total = evidence["physical_memory_mb"]
    if (
        plan["instance_name"].casefold() != instance.casefold()
        or plan["warnings"] != []
        or type(total) is not int
        or any(plan["inputs"][key] != value for key, value in inputs.items())
    ):
        raise ValueError("Unsafe or mismatched SQL Server memory sizing plan")

    for key, field, percent, default in (
        (_MIN, "min_memory_mb", low_pct, "configured"),
        (_MAX, "max_memory_mb", high_pct, "automatic"),
    ):
        source = "percent" if percent is not None else default
        if inputs[field] is not None:
            source = "explicit"
        current = plan["current"][field]
        target = plan["recommended"][field]
        delta = {"old": current["value"], "new": target} if current["value"] != target else None
        if (
            plan["sources"][field] != source
            or plan["changes"].get(field) != delta
            or (source == "explicit" and target != inputs[field])
            or (source == "configured" and target != current["value"])
            or any(
                current[k] != rows[key][k]
                for k in ("name", "value", "value_in_use", "minimum", "maximum")
            )
        ):
            raise ValueError("Inconsistent SQL Server memory sizing snapshot")
    minimum = plan["recommended"]["min_memory_mb"]
    maximum = plan["recommended"]["max_memory_mb"]
    if (
        type(minimum) is not int or type(maximum) is not int
        or not 0 <= minimum < maximum < total
        or maximum < 128
    ):
        raise ValueError("Invalid recommended SQL Server memory bounds")
    # The planner always recommends a maximum. Never manage it by omission.
    return (
        minimum if low_pct is not None else low,
        maximum if dynamic or high_pct is not None else high,
    )


def _reconcile(
    label, instance_name, min_memory_mb, max_memory_mb, *,
    reset=False, dynamic=False, low_pct=None, high_pct=None,
):
    ret = {"name": label, "result": True, "changes": {}, "comment": ""}
    try:
        test = __opts__.get("test", False)
        if type(test) is not bool:
            raise ValueError("test must be a boolean")
        if type(dynamic) is not bool:
            raise ValueError("dynamic_alloc must be a boolean")
        if dynamic and (max_memory_mb is not None or high_pct is not None):
            raise ValueError("dynamic_alloc conflicts with an explicit maximum")
        reader = _option_info
        rows = {key: _read(key, instance_name, reader) for key in (_MIN, _MAX)}
        if dynamic or low_pct is not None or high_pct is not None:
            min_memory_mb, max_memory_mb = _calculated(
                instance_name, rows, min_memory_mb, max_memory_mb, low_pct, high_pct, dynamic
            )
        current_max = rows[_MAX]["value_in_use"]
        if reset and current_max == _UNLIMITED:
            max_memory_mb = None
        desired = {_MIN: rows[_MIN]["value"], _MAX: current_max}
        changes = {}
        for key, value in ((_MIN, min_memory_mb), (_MAX, max_memory_mb)):
            if value is None:
                continue
            row = rows[key]
            desired[key], delta, _ = _config.plan(row, value, reader, instance_name)
            if delta:
                changes[key] = delta["value"]

        if max_memory_mb is not None and desired[_MAX] <= 0:
            raise ValueError("max_memory_mb must be positive")
        if desired[_MIN] > desired[_MAX]:
            raise ValueError("min_memory_mb cannot exceed max_memory_mb")
        if not changes:
            ret["comment"] = "SQL Server memory configuration is already in the desired state"
            return ret
        if test:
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
            actual = _read(key, instance_name, reader)
            observed = actual["value_in_use"] if reset and key == _MAX else actual["value"]
            if observed != desired[key]:
                raise ValueError(f"Cannot verify {key} after update")

        ret["comment"] = "Updated SQL Server memory settings"
    except ValueError as exc:
        ret.update(result=False, comment=str(exc))
    except Exception:
        ret.update(result=False, comment="Cannot reconcile SQL Server memory settings")
    return ret
