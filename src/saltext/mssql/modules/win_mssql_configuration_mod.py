"""SQL Server configuration options, memory, and MAXDOP management."""
from __future__ import annotations
import logging
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._sql import execute_query
from saltext.mssql.utils._platform import is_windows

log = logging.getLogger(__name__)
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
                SELECT name, value, value_in_use, minimum, maximum,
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
                SELECT name, value, value_in_use, minimum, maximum,
                       is_dynamic, is_advanced
                FROM sys.configurations WHERE name = ?
            """, (name,))["rows"]
        finally:
            conn.close()
        return {"result": True, "exists": bool(rows), "option": rows[0] if rows else None}
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def set_option(name, value, instance_name="MSSQLSERVER", confirm=False):
    """Set a numeric sp_configure option and report whether restart is required."""
    if confirm is not True:
        return {"result": False, "error": "Changing SQL Server configuration requires confirm=True"}
    try:
        info = option_info(name, instance_name)
        if not info.get("result") or not info.get("exists"):
            return {"result": False, "error": info.get("error", f"Unknown SQL Server configuration option {name!r}")}
        option = info["option"]
        numeric = int(value)
        if numeric < int(option["minimum"]) or numeric > int(option["maximum"]):
            raise ValueError(f"{name} must be between {option['minimum']} and {option['maximum']}")
        conn = connect(instance_name, __pillar__, 15, "master")
        try:
            cursor = conn.cursor()
            try:
                show_advanced = option_info("show advanced options", instance_name)
                restore_advanced = (
                    bool(option.get("is_advanced"))
                    and name.casefold() != "show advanced options"
                    and show_advanced.get("result")
                    and show_advanced.get("exists")
                    and int(show_advanced["option"]["value_in_use"]) == 0
                )
                if restore_advanced:
                    cursor.execute("EXEC sys.sp_configure ?, ?", ("show advanced options", 1))
                    cursor.execute("RECONFIGURE")
                cursor.execute("EXEC sys.sp_configure ?, ?", (name, numeric))
                cursor.execute("RECONFIGURE")
                if restore_advanced:
                    cursor.execute("EXEC sys.sp_configure ?, ?", ("show advanced options", 0))
                    cursor.execute("RECONFIGURE")
            finally:
                cursor.close()
        finally:
            conn.close()
        after = option_info(name, instance_name)
        if not after.get("result") or not after.get("exists"):
            return {"result": False, "error": after.get("error", "Unable to verify configuration")}
        state = after["option"]
        return {
            "result": True,
            "name": name,
            "value": state["value"],
            "value_in_use": state["value_in_use"],
            "is_dynamic": state["is_dynamic"],
            "pending_restart": int(state["value"]) != int(state["value_in_use"]),
        }
    except Exception as exc:
        log.warning("Unable to set SQL Server configuration option %s: %s", name, exc)
        return {"result": False, "error": str(exc)}
