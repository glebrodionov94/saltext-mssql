"""Local SQL Server discovery through the Windows registry."""
from __future__ import annotations
from typing import Any
from saltext.mssql.utils._platform import require_windows

_REGISTRY_PATH = r"SOFTWARE\Microsoft\Microsoft SQL Server\Instance Names\SQL"

def discover_instances() -> list[dict[str, Any]]:
    require_windows()
    import winreg
    found = []
    access = winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _REGISTRY_PATH, 0, access) as key:
            index = 0
            while True:
                try:
                    name, instance_id, _ = winreg.EnumValue(key, index)
                except OSError:
                    break
                service = "MSSQLSERVER" if name.upper() == "MSSQLSERVER" else "MSSQL" + "$" + name
                found.append({
                    "name": name,
                    "instance_id": instance_id,
                    "service_name": service,
                    "server": "localhost" if name.upper() == "MSSQLSERVER" else "localhost\\" + name,
                })
                index += 1
    except FileNotFoundError:
        return []
    return sorted(found, key=lambda x: (x["name"].upper() != "MSSQLSERVER", x["name"].casefold()))

def installed_odbc_drivers() -> list[str]:
    require_windows()
    try:
        import pyodbc
    except ImportError as exc:
        raise RuntimeError("pyodbc is missing; install saltext-mssql dependencies.") from exc
    return [str(x) for x in pyodbc.drivers() if "SQL Server" in x]
