"""Local SQL Server discovery through the Windows registry."""
from __future__ import annotations
import re
from copy import deepcopy
from time import monotonic as _clock
from typing import Any
from saltext.mssql.utils._connection import _local_server
from saltext.mssql.utils._platform import require_windows

_REGISTRY_PATH = r"SOFTWARE\Microsoft\Microsoft SQL Server\Instance Names\SQL"


def windows_instance(name):
    """Use the intersection of discovery and Windows registry selectors."""
    _local_server(name)
    if "#" in name:
        raise ValueError("Unsupported Windows SQL instance name")
    return name.upper()


def validate_instance_id(ident):
    """Validate the registry component, not a presumed copy of the instance name."""
    if not isinstance(ident, str) or not re.fullmatch(
        r"MSSQL(?:10_50|[0-9]+)\.[A-Za-z0-9_$#-]+", ident, re.ASCII | re.IGNORECASE
    ):
        raise ValueError("Invalid SQL Server registry instance ID")
    return ident


def discover_instances() -> list[dict[str, Any]]:
    require_windows()
    import winreg
    found = []
    names, ids = set(), set()
    access = winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)
    try:
        handle = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _REGISTRY_PATH, 0, access)
    except FileNotFoundError:
        return []
    with handle as key:
        index = 0
        while True:
            try:
                name, instance_id, kind = winreg.EnumValue(key, index)
            except OSError as exc:
                if getattr(exc, "winerror", None) == 259:
                    break
                raise
            if kind != winreg.REG_SZ:
                raise ValueError("Unexpected SQL Server registration type")
            validate_instance_id(instance_id)
            server = _local_server(name)
            if name.casefold() in names or instance_id.casefold() in ids:
                raise ValueError("Ambiguous SQL Server instance registration")
            names.add(name.casefold())
            ids.add(instance_id.casefold())
            service = "MSSQLSERVER" if name.upper() == "MSSQLSERVER" else "MSSQL" + "$" + name
            found.append({
                "name": name,
                "instance_id": instance_id,
                "service_name": service,
                "server": server,
            })
            index += 1
    return sorted(found, key=lambda x: (x["name"].upper() != "MSSQLSERVER", x["name"].casefold()))

def installed_odbc_drivers() -> list[str]:
    require_windows()
    try:
        import pyodbc
    except ImportError as exc:
        raise RuntimeError("pyodbc is missing; install saltext-mssql dependencies.") from exc
    return [str(x) for x in pyodbc.drivers() if "SQL Server" in x]


_cache = None


def s3_capability(server):
    """Version/edition gate shared by offline facts and live operations."""
    version = str(server.get("product_version") or "")
    edition = str(server.get("edition") or "")
    major = version.partition(".")[0]
    status, reason = "unknown", "Cannot determine native S3 support."
    if major.isdecimal() and int(major) < 16:
        status, reason = "unsupported", "Native S3 backup requires SQL Server 2022 (16.x) or later."
    elif "express" in edition.casefold() or server.get("engine_edition") == 4:
        status, reason = "unsupported", "SQL Server Express editions do not support native S3 backup."
    elif major.isdecimal() and any(label in edition.casefold() for label in (
        "standard", "enterprise", "developer", "evaluation", "web"
    )):
        status, reason = "supported", None
    return {"s3_status": status, "s3_backup_supported": status == "supported", "reason": reason}


def _value(path, key):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as handle:
            return winreg.QueryValueEx(handle, key)[0]
    except OSError:
        return None


def _service(name):
    code = service_code(name) if name else None
    return {1: "stopped", 2: "starting", 3: "stopping", 4: "running", 7: "paused"}.get(code, "unknown")


def service_code(name):
    """Read the numeric SCM state without parsing localized output."""
    if not name:
        return None
    import win32service as scm

    manager = scm.OpenSCManager(None, None, scm.SC_MANAGER_CONNECT)
    try:
        service = scm.OpenService(manager, name, scm.SERVICE_QUERY_STATUS)
        try:
            return scm.QueryServiceStatus(service)[1]
        finally:
            scm.CloseServiceHandle(service)
    finally:
        scm.CloseServiceHandle(manager)


def _driver_version(name):
    # Never open arbitrary paths from the ODBC registry (including UNC paths).
    import win32api

    match = re.fullmatch(r"ODBC Driver (17|18) for SQL Server", name)
    if not match:
        return None
    dll = win32api.GetSystemDirectory() + "\\msodbcsql" + match[1] + ".dll"
    info = win32api.GetFileVersionInfo(dll, "\\")
    high, low = info["FileVersionMS"], info["FileVersionLS"]
    return f"{high >> 16}.{high & 65535}.{low >> 16}.{low & 65535}"


def _probe(fn, *args):
    try:
        return fn(*args)
    except Exception:
        return None


def _details(item):
    base = r"SOFTWARE\Microsoft\Microsoft SQL Server" + "\\" + item.get("instance_id", "")
    setup = base + r"\Setup"
    net = base + r"\MSSQLServer\SuperSocketNetLib"
    version = _probe(_value, setup, "PatchLevel") or _probe(_value, setup, "Version")
    edition = _probe(_value, setup, "Edition")
    features = _probe(_value, setup, "FeatureList")
    components = re.findall(r"\b([A-Za-z0-9_]+)=3\b", features) if isinstance(features, str) else None
    endpoints = {}
    for key, path in (("tcp", "Tcp"), ("named_pipes", "Np"), ("shared_memory", "Sm")):
        enabled = _probe(_value, net + "\\" + path, "Enabled")
        endpoints[key] = bool(enabled) if enabled in (0, 1) else None
    for key, field in (("TcpPort", "tcp_port"), ("TcpDynamicPorts", "tcp_dynamic_ports")):
        ports = _probe(_value, net + r"\Tcp\IPAll", key)
        endpoints[field] = ports if isinstance(ports, str) and re.fullmatch(r"[0-9, ]*", ports) else None
    server = {"product_version": version, "edition": edition}
    status = _probe(_service, item.get("service_name")) or "unavailable"
    return {**item, **server, "build": version, "components": components, "endpoints": endpoints,
            "ip_all": {"tcp_port": endpoints["tcp_port"], "dynamic_ports": endpoints["tcp_dynamic_ports"]},
            "state": {"starting": "start_pending", "stopping": "stop_pending"}.get(status, status),
            "service_state": status,
            **s3_capability(server)}


def snapshot(scan, enumerate_drivers):
    instances = _probe(scan)
    drivers = _probe(enumerate_drivers)
    versions = {name: _probe(_driver_version, name) for name in drivers or []}
    driver_status = "unavailable" if drivers is None else "absent"
    if any(name in versions for name in ("ODBC Driver 17 for SQL Server", "ODBC Driver 18 for SQL Server")):
        driver_status = "available"
    return {
        "installed": None if instances is None else bool(instances),
        "status": "unavailable" if instances is None else ("installed" if instances else "absent"),
        "instances": [_details(item) for item in instances or []],
        "odbc_drivers": drivers or [], "driver_status": driver_status, "driver_versions": versions,
    }


def cached_snapshot(refresh=False):
    global _cache
    now = _clock()
    if refresh or _cache is None or not 0 <= now - _cache[0] < 60:
        _cache = (now, snapshot(discover_instances, installed_odbc_drivers))
    return deepcopy(_cache[1])
