"""Local ODBC connection handling."""
from __future__ import annotations
from collections.abc import Mapping
from typing import Any
from saltext.mssql.utils._platform import require_windows

def _odbc_value(value: object) -> str:
    return "{" + str(value).replace("}", "}}") + "}"

def _local_server(instance_name: str) -> str:
    name = str(instance_name or "MSSQLSERVER").strip()
    if name.upper() == "MSSQLSERVER":
        return "localhost"
    if not name or any(c in name for c in "\\;/"):
        raise ValueError("Invalid local SQL Server instance name")
    return "localhost\\" + name

def connect(instance_name: str = "MSSQLSERVER", pillar: Mapping[str, Any] | None = None,
            timeout: int = 5, database: str = "master", *, drivers=None):
    """Connect only to a SQL Server instance on this Minion."""
    require_windows()
    try:
        import pyodbc
    except ImportError as exc:
        raise RuntimeError("pyodbc is missing; install saltext-mssql dependencies.") from exc
    data = pillar or {}
    root = data.get("win_mssql", {})
    instances = root.get("instances", {}) if isinstance(root, Mapping) else {}
    cfg = instances.get(instance_name, {}) if isinstance(instances, Mapping) else {}
    if not isinstance(cfg, Mapping):
        cfg = {}
    # Inventory already enumerated SQL Server drivers for this call. Preserve
    # explicitly configured drivers whose names do not match that filter.
    configured = cfg.get("driver")
    available = drivers
    if available is None or (configured and configured not in available):
        available = [str(x) for x in pyodbc.drivers()]
    driver = configured or next(
        (x for x in ("ODBC Driver 18 for SQL Server", "ODBC Driver 17 for SQL Server") if x in available),
        None,
    )
    if not driver or driver not in available:
        raise RuntimeError(f"Microsoft ODBC Driver 18 or 17 not found. Detected: {available!r}")
    parts = [
        f"DRIVER={_odbc_value(driver)}",
        f"SERVER={_odbc_value(_local_server(instance_name))}",
        f"DATABASE={_odbc_value(database)}",
        "Encrypt=yes",
        f"TrustServerCertificate={'yes' if cfg.get('trust_server_certificate', False) else 'no'}",
        f"Connection Timeout={max(1, int(timeout))}",
        "APP=saltext-mssql",
    ]
    auth = str(cfg.get("authentication", "windows")).lower()
    if auth == "windows":
        parts.append("Trusted_Connection=yes")
    elif auth == "sql":
        user, password = cfg.get("username"), cfg.get("password")
        if not user or not password:
            raise ValueError("SQL Authentication requires username/password in protected Pillar.")
        parts.extend([f"UID={_odbc_value(user)}", f"PWD={_odbc_value(password)}"])
    else:
        raise ValueError("authentication must be 'windows' or 'sql'")
    return pyodbc.connect(";".join(parts) + ";", timeout=max(1, int(timeout)), autocommit=True)
