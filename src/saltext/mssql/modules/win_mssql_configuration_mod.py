"""SQL Server configuration options, memory, and MAXDOP management."""
from __future__ import annotations
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._sql import execute_query
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_configuration"

def __virtual__():
    if not is_windows():
        return False, "win_mssql_configuration is supported only on Windows Minions"
    return __virtualname__

def options(instance_name="MSSQLSERVER"):
    """Return all SQL Server configuration options and their effective values."""
    try:
        conn = connect(instance_name, __pillar__, 5, "master")
        try:
            rows = execute_query(conn, """
                SELECT name, CONVERT(bigint, value) AS value,
                       CONVERT(bigint, value_in_use) AS value_in_use,
                       CONVERT(bigint, minimum) AS minimum,
                       CONVERT(bigint, maximum) AS maximum,
                       is_dynamic, is_advanced
                FROM sys.configurations ORDER BY name
            """)["rows"]
        finally:
            conn.close()
        return {"result": True, "options": rows}
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def option_info(name, instance_name="MSSQLSERVER"):
    """Return one configuration option by its SQL Server name."""
    try:
        conn = connect(instance_name, __pillar__, 5, "master")
        try:
            rows = execute_query(conn, """
                SELECT name, CONVERT(bigint, value) AS value,
                       CONVERT(bigint, value_in_use) AS value_in_use,
                       CONVERT(bigint, minimum) AS minimum,
                       CONVERT(bigint, maximum) AS maximum,
                       is_dynamic, is_advanced
                FROM sys.configurations WHERE name = ?
            """, (name,))["rows"]
        finally:
            conn.close()
        return {"result": True, "exists": bool(rows), "option": rows[0] if rows else None}
    except Exception as exc:
        return {"result": False, "error": str(exc)}

_FLAG = "show advanced options"


def _read(name, instance):
    info = option_info(name, instance)
    if not info.get("result") or not info.get("exists"):
        raise ValueError(info.get("error") or f"Cannot read configuration option {name!r}")
    return info["option"]


def _advanced(instance):
    row = _read(_FLAG, instance)
    values = (row["value"], row["value_in_use"])
    if any(type(v) is not int for v in values) or values not in ((0, 0), (1, 1)):
        raise ValueError("Ambiguous configured/active show advanced options")
    return values[0]


def _write(instance, name, value):
    # Use a fresh autocommit connection even if the previous cursor failed.
    conn = connect(instance, __pillar__, 15, "master")
    try:
        cursor = conn.cursor()
        try:
            cursor.execute("EXEC sys.sp_configure ?, ?", (name, value))
            cursor.execute("RECONFIGURE")
        finally:
            cursor.close()
    finally:
        conn.close()


def _restore(instance):
    errors = []
    try:
        _write(instance, _FLAG, 0)
    except Exception as exc:
        errors.append(f"Restore failed: {exc}")
    try:
        if _advanced(instance) != 0:
            errors.append("show advanced options is still enabled")
            return errors, True
    except Exception as exc:
        errors.append(f"Cannot verify show advanced options: {exc}")
        return errors, True
    return errors, False


def set_option(name, value, instance_name="MSSQLSERVER", confirm=False):
    """Apply a numeric option immediately and verify the configured value.

    Requires exclusive configuration access. A failure may leave the target
    configured; inspect it before retrying. Cleanup concerns only the flag.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_configuration.set_option name='cost threshold for parallelism' value=5 confirm=True
    """
    if confirm is not True:
        return {"result": False, "error": "Changing SQL Server configuration requires confirm=True"}
    errors = []
    cleanup = []
    manual = temporary = False
    try:
        option = _read(name, instance_name)
        numeric = int(value)
        if not int(option["minimum"]) <= numeric <= int(option["maximum"]):
            raise ValueError(f"{name} must be between {option['minimum']} and {option['maximum']}")
        state = option
        direct = option["name"].casefold() == _FLAG
        if option["value"] != numeric or (direct and option["value_in_use"] != numeric):
            if option["is_advanced"] and not direct and _advanced(instance_name) == 0:
                # Arm cleanup before the first write: an exception can follow a commit.
                temporary = True
                _write(instance_name, _FLAG, 1)
                if _advanced(instance_name) != 1:
                    raise RuntimeError("Cannot verify temporary show advanced options")
            _write(instance_name, option["name"], numeric)
            state = _read(name, instance_name)
        if state["value"] != numeric or (direct and state["value_in_use"] != numeric):
            raise RuntimeError(f"Cannot verify requested value for {name}")
    except Exception as exc:
        errors.append(f"Configuration failed: {exc}")
    finally:
        if temporary:
            cleanup, manual = _restore(instance_name)
    if errors or cleanup:
        message = "; ".join(errors + cleanup)
        if manual:
            message += "; manual intervention required: inspect show advanced options"
        return {
            "result": False, "error": message, "cleanup_error": "; ".join(cleanup) or None,
            "manual_intervention_required": manual,
        }
    return {
        "result": True, "name": name, "value": state["value"],
        "value_in_use": state["value_in_use"], "is_dynamic": state["is_dynamic"],
        "pending_restart": not state["is_dynamic"] and state["value"] != state["value_in_use"],
    }
