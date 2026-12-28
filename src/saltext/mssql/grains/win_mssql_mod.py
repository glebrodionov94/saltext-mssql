"""Local SQL Server inventory grains for Windows Minions."""
from __future__ import annotations
from saltext.mssql.utils._discovery import cached_snapshot as _cached_snapshot
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql"

def __virtual__():
    if not is_windows():
        return False, "win_mssql grains are supported only on Windows"
    return __virtualname__

def win_mssql(refresh=False):
    """Return a local-only snapshot cached for 60 seconds per process."""
    if type(refresh) is not bool:
        raise ValueError("refresh must be boolean")
    return {"win_mssql": _cached_snapshot(refresh)}
