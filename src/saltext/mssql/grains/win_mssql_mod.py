"""Local SQL Server inventory grains for Windows Minions."""
from __future__ import annotations
import logging
from saltext.mssql.utils._discovery import discover_instances, installed_odbc_drivers
from saltext.mssql.utils._platform import is_windows

log = logging.getLogger(__name__)
__virtualname__ = "win_mssql"

def __virtual__():
    if not is_windows():
        return False, "win_mssql grains are supported only on Windows"
    return __virtualname__

def win_mssql():
    """Return lightweight local instance and ODBC driver inventory."""
    try:
        instances = discover_instances()
        drivers = installed_odbc_drivers()
        return {"win_mssql": {"installed": bool(instances), "instances": instances, "odbc_drivers": drivers}}
    except Exception as exc:
        log.warning("Unable to collect win_mssql grains: %s", exc)
        return {"win_mssql": {"installed": False, "error": str(exc)}}
