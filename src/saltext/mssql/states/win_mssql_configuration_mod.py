"""Idempotent state for SQL Server sp_configure options."""
from __future__ import annotations

from saltext.mssql.utils import _configuration as _config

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
        option, desired, changes, _ = _config.read_plan(
            name, value, instance_name, reader
        )
        restart = not option["is_dynamic"] and option["value_in_use"] != desired
        restart_notice = f"; restart required for SQL Server instance {instance_name!r}"
        suffix = restart_notice if restart else ""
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
            ret["comment"] += restart_notice
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret


_MIN = "min server memory (mb)"
_MAX = "max server memory (mb)"


def _catalog(instance):
    try:
        snapshot = __salt__["win_mssql_configuration.options"](instance_name=instance)
        if snapshot["result"] is not True or not snapshot["options"]:
            raise ValueError
        rows = {}
        for row in snapshot["options"]:
            key = row["name"].casefold()
            if (
                not key.strip() or key in rows
                or any(type(row[k]) is not int for k in ("value", "value_in_use", "minimum", "maximum"))
                or row["minimum"] > row["maximum"]
                or any(type(row[k]) is not bool for k in ("is_dynamic", "is_advanced"))
            ):
                raise ValueError
            rows[key] = row
        return rows
    except Exception:
        raise ValueError(_config.READ_ERROR) from None


def _plan_settings(rows, options, instance):
    def reader(name, _instance):
        return {"result": True, "exists": True, "option": rows[name.casefold()]}

    pending = {key: row["name"] for key, row in rows.items() if _config.pending_change(row)}
    desired = {}
    changes = {}
    restart = []
    for name, value in options.items():
        if not isinstance(name, str) or not name.strip() or name.casefold() in desired:
            raise ValueError("Expected unique nonblank configuration names")
        key = name.casefold()
        if key not in rows:
            raise ValueError("Unknown SQL Server configuration option")
        row = rows[key]
        other = [label for k, label in pending.items() if k != key]
        desired[key], delta, _ = _config.plan(
            dict(row, pending_options=other), value, reader, instance
        )
        if delta:
            changes[key] = next(iter(delta.values()))
        if not row["is_dynamic"] and row["value_in_use"] != desired[key]:
            restart.append(key)
    if len(restart) > 1 and changes:
        raise ValueError("Apply only one restart-requiring change at a time")
    if _MIN in desired or _MAX in desired:
        for bound in (_MIN, _MAX):
            row = rows.get(bound)
            if not row or not row["is_dynamic"] or not row["is_advanced"] or _config.pending_change(row):
                raise ValueError("Invalid or inactive SQL Server memory setting")
            if bound != _MAX or row["value"] != 0:
                _config.validate_value(row, row["value"])
        current_max = rows[_MAX]["value_in_use"]
        low = desired.get(_MIN, rows[_MIN]["value"])
        high = desired.get(_MAX, current_max)
        if high <= 0 or low > high:
            raise ValueError("Invalid minimum and maximum SQL Server memory bounds")
        # Do not let an intermediate minimum exceed the previous maximum.
        first = _MAX if low > current_max else _MIN
        if first in changes:
            changes = {first: changes[first], **changes}
    # A new static discrepancy would block every subsequent RECONFIGURE.
    if changes and restart:
        key = restart[0]
        changes[key] = changes.pop(key)
    return desired, changes, restart


def settings(name, options, instance_name="MSSQLSERVER"):
    """Manage a nonempty dictionary of SQL Server options under exclusive access.

    ``name`` labels the state. Test mode previews without writes. Matching
    options return no changes, even when a static setting needs a restart.
    Separate writes are not atomic. This state never restarts SQL Server.

    .. code-block:: yaml

        workload:
          win_mssql_configuration.settings:
            - instance_name: MSSQLSERVER
            - options:
                max degree of parallelism: 4
                cost threshold for parallelism: 50
    """
    ret = {"name": name, "result": True, "changes": {}, "comment": ""}
    try:
        test = __opts__.get("test", False)
        if type(test) is not bool:
            raise ValueError("test must be a boolean")
        if not isinstance(options, dict) or not options:
            raise ValueError("Expected a nonempty dictionary of configuration options")
        rows = _catalog(instance_name)
        desired, changes, restart = _plan_settings(rows, options, instance_name)
        if not changes:
            ret["comment"] = "SQL Server settings are already configured"
        elif test:
            ret.update(result=None, changes={rows[k]["name"]: v for k, v in changes.items()},
                       comment="SQL Server settings would be updated")
        else:
            restart = _apply_settings(ret, rows, desired, changes, instance_name)
        if restart:
            ret["comment"] += f"; restart required for SQL Server instance {instance_name!r}"
    except ValueError as exc:
        ret.update(result=False, comment=str(exc))
    except Exception:
        ret.update(result=False, comment="Cannot reconcile SQL Server settings")
    return ret


def _apply_settings(ret, rows, desired, changes, instance):
    for key in changes:
        label = rows[key]["name"]
        try:
            result = __salt__["win_mssql_configuration.set_option"](
                label, desired[key], instance_name=instance, confirm=True
            )
        except Exception:
            raise ValueError(f"Cannot update SQL Server option {label!r}") from None
        delta = result.get("changes")
        if delta:
            ret["changes"][label] = next(iter(delta.values()))
        if result.get("result") is not True:
            message = f"Cannot update SQL Server option {label!r}"
            if result.get("manual_intervention_required"):
                message += "; inspect show advanced options"
            if result.get("pending_restart"):
                message += f"; restart required for SQL Server instance {instance!r}"
            raise ValueError(message)

    actual = _catalog(instance)
    _, outstanding, restart = _plan_settings(actual, desired, instance)
    if outstanding or any(actual[k]["is_dynamic"] != rows[k]["is_dynamic"] for k in desired):
        raise ValueError("Cannot verify SQL Server settings after update")
    ret["comment"] = "Verified SQL Server settings"
    return restart
