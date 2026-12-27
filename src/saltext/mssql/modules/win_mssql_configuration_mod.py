"""SQL Server configuration options, memory, and MAXDOP management."""
from __future__ import annotations

import re
from contextlib import contextmanager as _contextmanager

from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows
from saltext.mssql.utils._sql import execute_query

__virtualname__ = "win_mssql_configuration"
_FLAG = "show advanced options"
_READ_ERROR = "Cannot read SQL Server configuration"


def __virtual__():
    if not is_windows():
        return False, "win_mssql_configuration is supported only on Windows Minions"
    return __virtualname__


def options(instance_name="MSSQLSERVER"):
    """Return all SQL Server configuration options and their effective values.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_configuration.options
    """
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
    except Exception:
        return {"result": False, "error": _READ_ERROR}


def _desired(option, value):
    if isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]+", value):
        value = int(value)
    if type(value) is not int:
        raise ValueError("SQL Server configuration requires an integer")
    if not option["minimum"] <= value <= option["maximum"]:
        raise ValueError(
            f"{option['name']} must be between {option['minimum']} and {option['maximum']}"
        )
    return value


def _pending(row):
    # SQL Server reports these effective defaults even on a clean instance.
    return row["value"] != row["value_in_use"] and not (
        row["is_dynamic"] and row["value"] == 0 and
        (row["name"].casefold(), row["value_in_use"]) in {
            ("min server memory (mb)", 16), ("max server memory (mb)", 2147483647),
        }
    )


def _plan(option, value, pending, reader, instance):
    desired = _desired(option, value)
    changes = {}
    if option["value"] != desired:
        changes["value"] = {"old": option["value"], "new": desired}
    elif option["name"].casefold() == _FLAG and option["value_in_use"] != desired:
        changes["value_in_use"] = {"old": option["value_in_use"], "new": desired}
    elif option["is_dynamic"] and _pending(option):
        raise ValueError(f"{option['name']} is not active; inspect before retrying")
    if changes and pending:
        raise ValueError("Pending SQL Server options: " + ", ".join(pending))
    temporary = False
    if changes and option["is_advanced"] and option["name"].casefold() != _FLAG:
        temporary = _advanced(instance, reader) == 0
        if temporary and _pending(option):
            raise ValueError(f"Enabling advanced options could activate pending {option['name']}")
    return desired, changes, temporary


def _snapshot(conn, name):
    rows = execute_query(conn, """
        SELECT name, CONVERT(bigint, value) AS value,
               CONVERT(bigint, value_in_use) AS value_in_use,
               CONVERT(bigint, minimum) AS minimum,
               CONVERT(bigint, maximum) AS maximum,
               is_dynamic, is_advanced
        FROM sys.configurations
        WHERE name = ? OR CONVERT(bigint, value) <> CONVERT(bigint, value_in_use)
        ORDER BY name
    """, (name,))["rows"]
    option = None
    pending = {}
    for row in rows:
        if row["name"].casefold() == name.casefold():
            if option is not None:
                raise ValueError("Ambiguous SQL Server option")
            option = row
        elif _pending(row):
            pending[row["name"]] = (row["value"], row["value_in_use"])
    return {"result": True, "exists": option is not None, "option": option,
            "pending_options": pending}


def option_info(name, instance_name="MSSQLSERVER"):
    """Return an option and unrelated configured/active pairs in pending_options.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_configuration.option_info name='remote access'
    """
    try:
        conn = connect(instance_name, __pillar__, 5, "master")
        try:
            return _snapshot(conn, name)
        finally:
            conn.close()
    except Exception:
        return {"result": False, "error": _READ_ERROR}



def _read(name, instance, reader):
    # A Salt reader can raise or return a failure containing provider details.
    try:
        info = reader(name, instance)
    except Exception:
        raise ValueError(_READ_ERROR) from None
    if not isinstance(info, dict) or info.get("result") is not True:
        raise ValueError(_READ_ERROR)
    if not info.get("exists"):
        raise ValueError(f"Unknown configuration option {name!r}")
    option = info["option"]
    if type(option.get("value")) is not int or type(option.get("value_in_use")) is not int:
        raise ValueError(_READ_ERROR)
    return {**option, "pending_options": info.get("pending_options", {})}


def _advanced(instance, reader):
    row = _read(_FLAG, instance, reader)
    values = (row["value"], row["value_in_use"])
    if any(type(v) is not int for v in values) or values not in ((0, 0), (1, 1)):
        raise ValueError("Ambiguous configured/active show advanced options")
    return values[0]


def _guard(conn, name, allowed):
    try:
        info = _snapshot(conn, name)
    except Exception:
        raise ValueError(_READ_ERROR) from None
    if not info["exists"]:
        raise ValueError(f"Cannot verify configuration option {name!r}")
    conflicts = [key for key, pair in info["pending_options"].items()
                 if allowed.get(key) != pair]
    if conflicts:
        raise ValueError("Pending SQL Server options: " + ", ".join(conflicts))
    return info["option"]


def _execute(conn, statement, params=None):
    cursor = conn.cursor()
    try:
        if params is None:
            cursor.execute(statement)
        else:
            cursor.execute(statement, params)
        # pyodbc can surface a refusal only when advancing to the next result.
        while cursor.nextset():
            pass
    finally:
        cursor.close()


def _configure(conn, name, value, allowed):
    _execute(conn, "EXEC sys.sp_configure ?, ?", (name, value))
    # sp_configure stages a value; RECONFIGURE applies *all* staged options.
    staged = _guard(conn, name, allowed)
    if staged["value"] != value:
        raise RuntimeError(f"Unexpected pending value for {name}")
    _execute(conn, "RECONFIGURE")


@_contextmanager
def _write_connection(instance):
    try:
        conn = connect(instance, __pillar__, 15, "master")
    except Exception:
        raise RuntimeError("Cannot open SQL Server configuration connection") from None
    try:
        yield conn
    finally:
        try:
            conn.close()
        except Exception:
            raise RuntimeError("Cannot close SQL Server configuration connection") from None


def _write(instance, option, value):
    name = option["name"]
    with _write_connection(instance) as conn:
        current = _guard(conn, name, {})
        if any(current[key] != option[key] for key in ("value", "value_in_use")):
            raise RuntimeError(f"Configuration option {name} changed before write")
        _configure(conn, name, value, {})


def _restore(instance, allowed):
    errors = []
    try:
        # A previous cursor may have failed after committing. Reconnect and
        # distinguish a refused enable from an inactive but staged enable.
        with _write_connection(instance) as conn:
            row = _guard(conn, _FLAG, allowed)
            pair = (row["value"], row["value_in_use"])
            if pair in ((1, 0), (1, 1)):
                _configure(conn, _FLAG, 0, allowed)
            elif pair != (0, 0):
                raise RuntimeError("Unexpected show advanced options during cleanup")
    except Exception as exc:
        errors.append(f"Restore failed: {exc}")
    try:
        if _advanced(instance, option_info) != 0:
            errors.append("show advanced options is still enabled")
            return errors, True
    except Exception as exc:
        errors.append(f"Cannot verify show advanced options: {exc}")
        return errors, True
    return errors, False


def _verify(state, numeric):
    if state["value"] != numeric or (state["is_dynamic"] and _pending(state)):
        raise RuntimeError(f"Cannot verify requested value for {state['name']}")


def set_option(name, value, instance_name="MSSQLSERVER", confirm=False):
    """Apply a numeric option immediately and verify the configured value.

    Requires literal confirm=True and exclusive configuration access. No preview.
    Return configured and active values, changes and pending_restart on success.
    Unrelated pending options block RECONFIGURE. Inspect the target after a
    failure before retrying; cleanup only concerns the temporary advanced flag.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_configuration.set_option name='remote access' value=1 confirm=True
    """
    if confirm is not True:
        return {"result": False, "error": "Changing SQL Server configuration requires confirm=True"}
    errors = []
    cleanup = []
    allowed = {}
    manual = temporary = False
    try:
        option = _read(name, instance_name, option_info)
        numeric, changes, enable = _plan(
            option, value, option["pending_options"], option_info, instance_name
        )
        state = option
        if changes:
            if enable:
                with _write_connection(instance_name) as conn:
                    flag = _guard(conn, _FLAG, {})
                    if (flag["value"], flag["value_in_use"]) != (0, 0):
                        raise RuntimeError("show advanced options changed before enable")
                    # Arm only after preflight but before the first possible commit.
                    temporary = True
                    _configure(conn, _FLAG, 1, {})
                if _advanced(instance_name, option_info) != 1:
                    raise RuntimeError("Cannot verify temporary show advanced options")
            _write(instance_name, option, numeric)
            state = _read(name, instance_name, option_info)
            # Only a successfully reconfigured static target can legitimately
            # remain pending while we switch the temporary flag back off.
            if not state["is_dynamic"] and state["value"] == numeric:
                allowed[state["name"]] = (numeric, state["value_in_use"])
        _verify(state, numeric)
    except Exception as exc:
        errors.append(f"Configuration failed: {exc}")
    finally:
        if temporary:
            cleanup, manual = _restore(instance_name, allowed)
    if temporary and not errors:
        try:
            state = _read(name, instance_name, option_info)
            _verify(state, numeric)
        except Exception as exc:
            errors.append(f"Final configuration verification failed: {exc}")
    result = {"result": not (errors or cleanup), "changes": {}}
    if not errors:
        result.update(
            name=name,
            changes=changes,
            value=state["value"],
            value_in_use=state["value_in_use"],
            is_dynamic=state["is_dynamic"],
            pending_restart=not state["is_dynamic"] and state["value"] != state["value_in_use"],
        )
    if errors or cleanup:
        message = "; ".join(errors + cleanup)
        if manual:
            message += "; manual intervention required: inspect show advanced options"
        result.update(
            error=message,
            cleanup_error="; ".join(cleanup) or None,
            manual_intervention_required=manual,
        )
    return result
