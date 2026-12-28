"""Manage SQL Server memory settings and current memory use."""

from contextlib import closing as _closing

from saltext.mssql.utils import _configuration as _config
from saltext.mssql.utils import _operation, _sizing
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows
from saltext.mssql.utils._sql import execute_query

__virtualname__ = "win_mssql_memory"


def __virtual__():
    if not is_windows():
        return False, "win_mssql_memory is supported only on Windows Minions"
    return __virtualname__


_MEMORY_SQL = """
    SELECT CONVERT(bigint, mn.value) AS min_server_memory_configured_mb,
           CONVERT(bigint, mn.value_in_use) AS min_server_memory_active_mb,
           CONVERT(bigint, mx.value) AS max_server_memory_configured_mb,
           CONVERT(bigint, mx.value_in_use) AS max_server_memory_active_mb,
           s.total_physical_memory_kb, s.available_physical_memory_kb,
           p.physical_memory_in_use_kb, p.locked_page_allocations_kb,
           p.large_page_allocations_kb,
           i.committed_kb AS total_server_memory_kb,
           i.committed_target_kb AS target_server_memory_kb,
           s.system_high_memory_signal_state, s.system_low_memory_signal_state,
           p.process_physical_memory_low, p.process_virtual_memory_low
    FROM sys.dm_os_sys_memory AS s
    CROSS JOIN sys.dm_os_process_memory AS p
    CROSS JOIN sys.dm_os_sys_info AS i
    CROSS JOIN sys.configurations AS mn
    CROSS JOIN sys.configurations AS mx
    WHERE mn.name = N'min server memory (MB)' AND mx.name = N'max server memory (MB)'
"""

_SIZES = (
    "min_server_memory_configured_mb",
    "min_server_memory_active_mb",
    "max_server_memory_configured_mb",
    "max_server_memory_active_mb",
    "total_physical_memory_kb",
    "available_physical_memory_kb",
    "physical_memory_in_use_kb",
    "locked_page_allocations_kb",
    "large_page_allocations_kb",
    "total_server_memory_kb",
    "target_server_memory_kb",
)
_FLAGS = (
    "system_high_memory_signal_state",
    "system_low_memory_signal_state",
    "process_physical_memory_low",
    "process_virtual_memory_low",
)


def info(instance_name="MSSQLSERVER"):
    """Return a read-only memory snapshot for one local SQL Server instance.

    On success, ``item.state`` contains configured and active limits in MB, OS,
    process and server measurements in KB and boolean memory signals.
    Stable limits also return ``item.settings`` for memory.managed, normalizing
    a proven unlimited maximum to 2147483647 without changing the raw row.
    Requires VIEW SERVER STATE on SQL Server 2019 or VIEW SERVER PERFORMANCE
    STATE on SQL Server 2022 and later. Read failures return ``result: False``
    and a sanitized error instead of partial measurements.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_memory.info instance_name=MSSQLSERVER
    """
    try:
        with _closing(connect(instance_name, __pillar__, 5, "master")) as conn:
            (row,) = execute_query(conn, _MEMORY_SQL)["rows"]
        if row.keys() != set(_SIZES + _FLAGS):
            raise ValueError("Unexpected memory fields")
        if any(type(row[key]) is not int or row[key] < 0 for key in _SIZES):
            raise ValueError("Invalid memory size")
        for key in _FLAGS:
            if type(row[key]) not in (int, bool) or row[key] not in (0, 1):
                raise ValueError("Invalid memory signal")
            row[key] = bool(row[key])
        settings = {}
        low, low_active, high, high_active = (row[k] for k in _SIZES[:4])
        if high == 0 and high_active == 2147483647:
            high = high_active
        if (low == low_active or (low, low_active) == (0, 16)) and low <= high == high_active and high > 0:
            settings = {"min_memory_mb": low, "max_memory_mb": high}
        return {"result": True, "exists": True, "item": {
            "id": {}, "scope": {"instance_name": instance_name}, "settings": settings, "state": row,
        }}
    except Exception:
        return {
            "result": False,
            "error": (
                "Cannot read SQL Server memory. Check connectivity and VIEW SERVER STATE "
                "(2019) or VIEW SERVER PERFORMANCE STATE (2022 and later)."
            ),
        }

_MIN = "min server memory (MB)"
_MAX = "max server memory (MB)"
_UNLIMITED = 2147483647


_FIELDS = {_MIN: "min_memory_mb", _MAX: "max_memory_mb"}


def _option_info(name, instance):
    return _config.option(__salt__["win_mssql_configuration.option_info"], name, instance)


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
        raise _config.Refusal(f"Invalid or inactive SQL Server setting: {key}")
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
    policy = _sizing.Policy(**inputs)
    try:
        response = __salt__["win_mssql_sizing.plan"](instance_name=instance, **inputs)
        plan = _sizing.verified(response, instance, policy)
    except Exception:
        raise _config.Refusal("Cannot verify SQL Server memory sizing plan") from None
    if plan["warnings"]:
        raise _config.Refusal("Unsafe SQL Server memory sizing plan")
    for key, field in ((_MIN, "min_memory_mb"), (_MAX, "max_memory_mb")):
        if any(rows[key][k] != v for k, v in plan["current"][field].items()):
            raise _config.Refusal("Inconsistent SQL Server memory sizing snapshot")
    minimum = plan["recommended"]["min_memory_mb"]
    maximum = plan["recommended"]["max_memory_mb"]
    # The planner always recommends a maximum. Never manage it by omission.
    return (
        minimum if low_pct is not None else low,
        maximum if dynamic or high_pct is not None else high,
    )


def manage(settings, instance_name="MSSQLSERVER", confirm=False, test=False):
    """Plan or verify memory bounds under exclusive access. No MAXDOP changes.

    Use min_memory_mb/max_memory_mb or integer min_memory_percent (0..99)
    and max_memory_percent (1..99). dynamic_alloc=True chooses an automatic
    maximum. Omitted bounds are preserved. Writes are separate; inspect
    partial or uncertain outcomes before retrying.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_memory.manage settings='{"max_memory_mb": 8192}' test=True
    """
    confirmed = {}
    stage = "validate"
    try:
        _config.guard(instance_name, test, confirm)
        allowed = {"min_memory_mb", "max_memory_mb", "min_memory_percent", "max_memory_percent", "dynamic_alloc"}
        if (not isinstance(settings, dict) or not settings or settings.keys() - allowed
                or None in settings.values()):
            raise _config.Refusal("Specify non-null memory settings")
        dynamic = settings.get("dynamic_alloc", False)
        if type(dynamic) is not bool:
            raise _config.Refusal("dynamic_alloc must be a boolean")
        policy = _sizing.Policy(**{k: _config.integer(v) if k.endswith("_mb") else v
                                  for k, v in settings.items() if k != "dynamic_alloc"})
        min_memory_mb, max_memory_mb = policy.min_memory_mb, policy.max_memory_mb
        low_pct, high_pct = policy.min_memory_percent, policy.max_memory_percent
        if dynamic and (max_memory_mb is not None or high_pct is not None):
            raise _config.Refusal("dynamic_alloc conflicts with an explicit maximum")
        stage = "preflight"
        reader = _option_info
        rows = {key: _read(key, instance_name, reader) for key in (_MIN, _MAX)}
        if dynamic or low_pct is not None or high_pct is not None:
            min_memory_mb, max_memory_mb = _calculated(
                instance_name, rows, min_memory_mb, max_memory_mb, low_pct, high_pct, dynamic
            )
        current_max = rows[_MAX]["value_in_use"]
        if (current_max == _UNLIMITED and type(max_memory_mb) in (int, str)
                and max_memory_mb in (_UNLIMITED, str(_UNLIMITED))):
            max_memory_mb = None
        desired = {_MIN: rows[_MIN]["value"], _MAX: current_max}
        changes = {}
        for key, value in ((_MIN, min_memory_mb), (_MAX, max_memory_mb)):
            if value is None:
                continue
            row = rows[key]
            desired[key], delta, _ = _config.plan(row, value, reader, instance_name)
            if delta:
                changes[_FIELDS[key]] = delta["value"]

        if max_memory_mb is not None and desired[_MAX] <= 0:
            raise _config.Refusal("max_memory_mb must be positive")
        if desired[_MIN] > desired[_MAX]:
            raise _config.Refusal("min_memory_mb cannot exceed max_memory_mb")
        if not changes:
            return _operation.outcome("noop", "SQL Server memory configuration already matches")
        order = (_MAX, _MIN) if desired[_MIN] > current_max else (_MIN, _MAX)
        if test:
            plan = {_FIELDS[k]: changes[_FIELDS[k]] for k in order if _FIELDS[k] in changes}
            return _operation.outcome("planned", "SQL Server memory settings would be updated", plan)
        for key in order:
            field = _FIELDS[key]
            if field not in changes:
                continue
            stage = "apply"
            result = __salt__["win_mssql_configuration.set_option"](
                key, desired[key], instance_name=instance_name, confirm=True
            )
            delta = _config.verified_delta(result, key, desired[key])
            if result.get("result") is not True:
                if delta and result.get("is_dynamic") is True and "value" in delta:
                    confirmed[field] = delta["value"]
                manual = result.get("manual_intervention_required") is True
                message = f"Cannot set {key}; inspect before retrying"
                if manual:
                    message += "; manual intervention required: inspect show advanced options"
                status = "uncertain" if result.get("status") == "uncertain" else ("partial" if confirmed else "failed")
                return _operation.outcome(status, message, confirmed, stage=stage, code="option_failed",
                                          manual_intervention_required=manual)
            stage = "readback"
            actual = _read(key, instance_name, reader)
            if actual["value_in_use" if key == _MAX else "value"] != desired[key]:
                raise _config.Refusal(f"Cannot verify {key} after update")
            if delta:
                confirmed[field] = delta["value"]
        for key in (_MIN, _MAX):
            final = _read(key, instance_name, reader)
            if final["value_in_use" if key == _MAX else "value"] != desired[key]:
                raise _config.Refusal("Cannot verify final memory bounds")
        return _operation.outcome("applied" if confirmed else "noop", "Verified SQL Server memory settings", confirmed)
    except Exception as exc:
        message = str(exc) if isinstance(exc, (_config.Refusal, _sizing.Refusal)) else "Cannot reconcile SQL Server memory settings"
        status = "uncertain" if stage in ("apply", "readback") else "failed"
        return _operation.outcome(status, message, confirmed, stage=stage, code="memory_failed")
