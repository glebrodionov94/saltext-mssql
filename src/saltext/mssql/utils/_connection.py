"""Local ODBC connections using already compiled Salt Pillar."""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from typing import Any

from saltext.mssql.utils import _odbc
from saltext.mssql.utils._platform import require_windows

_DRIVERS = ("ODBC Driver 18 for SQL Server", "ODBC Driver 17 for SQL Server")
_OPTIONS = {"driver", "authentication", "username", "password", "encrypt", "trust_server_certificate"}


def _odbc_value(value: str) -> str:
    return "{" + value.replace("}", "}}") + "}"


def _local_server(instance_name: str) -> str:
    if not isinstance(instance_name, str) or not re.fullmatch(r"[A-Za-z0-9_$#]{1,16}", instance_name):
        raise ValueError("Invalid local SQL Server instance name")
    if instance_name.upper() == "MSSQLSERVER":
        return "localhost"
    return "localhost\\" + instance_name


class InvalidProfile(ValueError):
    """Invalid connection settings; messages contain no profile data."""


def _mapping(value):
    if not isinstance(value, Mapping):
        raise InvalidProfile("Invalid SQL Server Pillar mapping")
    return value


def pillar_root(pillar):
    """Reject partial compilations before accessing any MSSQL credentials."""
    return read_root(_mapping(pillar).get)


def read_root(get):
    """Use in-memory pillar.get for beacons which lack a __pillar__ mapping."""
    if get("_errors", []):
        raise InvalidProfile("Pillar compilation failed")
    return _mapping(get("win_mssql", {}))


def _instance_options(root, instance_name):
    instances = _mapping(root.get("instances", {}))
    # Windows instance names are case-insensitive. Never bypass a SQL profile
    # by spelling its name differently, or pick between ambiguous profiles.
    matches = []
    for key in instances:
        _local_server(key)
        if key.upper() == instance_name.upper():
            matches.append(key)
    if len(matches) > 1:
        raise InvalidProfile("Ambiguous SQL Server instance profile")
    return _mapping(instances[matches[0]]) if matches else {}


def profile_snapshot(root, instance_name):
    """Keep only validated scalar options for one local worker, never Salt objects."""
    cfg = _instance_options(root, instance_name)
    options = {key: cfg.get(key) for key in cfg}
    _profile(options)
    return {"win_mssql": {"instances": {instance_name: options}}}


def _profile(cfg):
    driver = cfg.get("driver")
    if set(cfg) - _OPTIONS or ("driver" in cfg and driver not in _DRIVERS):
        raise InvalidProfile("Unsupported SQL Server connection option or driver")
    if cfg.get("encrypt", True) is not True:
        raise InvalidProfile("encrypt must be true")
    trust = cfg.get("trust_server_certificate", False)
    if not isinstance(trust, bool):
        raise InvalidProfile("trust_server_certificate must be a boolean")
    return driver, trust, _authentication(cfg)


def resolved_credential(value):
    if (
        not isinstance(value, str)
        or not value.strip()
        or "\x00" in value
        or value.lstrip().lower().startswith("sdb:")
    ):
        raise InvalidProfile("SQL Authentication requires resolved credentials in protected Pillar.")
    return value


def _authentication(cfg):
    auth = cfg.get("authentication", "windows")
    if isinstance(auth, str) and auth.lower() == "windows":
        if "username" in cfg or "password" in cfg:
            raise InvalidProfile("Windows Authentication does not accept SQL credentials")
        return ["Trusted_Connection=yes"]
    if isinstance(auth, str) and auth.lower() == "sql":
        user = resolved_credential(cfg.get("username"))
        password = resolved_credential(cfg.get("password"))
        return [f"UID={_odbc_value(user)}", f"PWD={_odbc_value(password)}"]
    raise InvalidProfile("authentication must be 'windows' or 'sql'")


def _connection_profile(pillar, instance_name):
    try:
        root = pillar_root({} if pillar is None else pillar)
        return _profile(_instance_options(root, instance_name))
    except InvalidProfile:
        raise
    except Exception:
        pass
    raise InvalidProfile("Cannot read SQL Server Pillar profile")


def _login_timeout(value):
    try:
        seconds = max(1, int(value))
    except (ValueError, TypeError, OverflowError):
        pass
    else:
        # pyodbc reads the login timeout as a signed C long on Windows.
        if seconds <= 2**31 - 1:
            return seconds
    raise ValueError("Invalid login timeout")


def _provider():
    try:
        import pyodbc

        return pyodbc
    except ImportError:
        error = RuntimeError("pyodbc is missing; install saltext-mssql dependencies.")
    except Exception:
        error = _odbc.ODBCError("ODBC provider initialization failed")
    raise error


def connect(
    instance_name: str = "MSSQLSERVER",
    pillar: Mapping[str, Any] | None = None,
    timeout: int = 5,
    database: str = "master",
    *,
    drivers=None,
    restricted_reader=False,
):
    """Connect only to a SQL Server instance on this Minion."""
    require_windows()
    server = _local_server(instance_name)
    configured, trust, auth = _connection_profile(pillar, instance_name)
    if (
        not isinstance(database, str)
        or not database.strip()
        or "\x00" in database
        or len(database) > 128
    ):
        raise ValueError("Invalid database name")
    timeout = _login_timeout(timeout)
    pyodbc = _provider()
    available = _odbc.installed_drivers(pyodbc, drivers)
    driver = configured or next((x for x in _DRIVERS if x in available), None)
    if not driver or driver not in available:
        raise RuntimeError("Required Microsoft ODBC Driver 18 or 17 not found")
    parts = [
        f"DRIVER={_odbc_value(driver)}",
        f"SERVER={_odbc_value(server)}",
        f"DATABASE={_odbc_value(database)}",
        "Encrypt=yes",
        f"TrustServerCertificate={'yes' if trust else 'no'}",
        f"Connection Timeout={timeout}",
        # WITH NO REVERT sessions cannot safely return to the ordinary ODBC pool.
        f"APP=saltext-mssql-reader-{uuid.uuid4().hex}" if restricted_reader else "APP=saltext-mssql",
        *auth,
    ]
    return _odbc.open_connection(pyodbc, ";".join(parts) + ";", timeout)
