"""Windows platform guards."""
from __future__ import annotations
import platform

def is_windows() -> bool:
    return platform.system() == "Windows"

def require_windows() -> None:
    if not is_windows():
        raise RuntimeError(
            "saltext-mssql is Windows-only. Run it on the Windows Salt Minion "
            "installed on the same host as SQL Server."
        )
