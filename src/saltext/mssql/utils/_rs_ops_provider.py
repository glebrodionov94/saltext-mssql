"""Read only the selected local report service and its 64-bit registration."""

import ntpath
import re
from pathlib import PureWindowsPath

from saltext.mssql.utils._platform import require_windows

_SERVICES = {"SSRS": "SQLServerReportingServices", "PBIRS": "PowerBIReportServer"}
_BASE = r"SOFTWARE\Microsoft\Microsoft SQL Server"
_STATUS = {
    1: "stopped",
    2: "starting",
    3: "stopping",
    4: "running",
    5: "resuming",
    6: "pausing",
    7: "paused",
}


def product(name):
    if not isinstance(name, str) or not name.isascii() or name.upper() not in _SERVICES:
        raise ValueError
    return name.upper()


def value(key, field):
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, _BASE + "\\" + key, 0,
            winreg.KEY_QUERY_VALUE | winreg.KEY_WOW64_64KEY,
        ) as handle:
            data, kind = winreg.QueryValueEx(handle, field)
    except FileNotFoundError:
        return None
    if kind != winreg.REG_SZ:
        raise ValueError
    return data


def _service(service):
    import win32service as scm

    manager = scm.OpenSCManager(None, None, scm.SC_MANAGER_CONNECT)
    try:
        try:
            handle = scm.OpenService(manager, service, scm.SERVICE_QUERY_STATUS)
        except scm.error as exc:
            if exc.winerror == 1060:  # ERROR_SERVICE_DOES_NOT_EXIST only
                return None
            raise
        try:
            return _STATUS[scm.QueryServiceStatus(handle)[1]]
        finally:
            scm.CloseServiceHandle(handle)
    finally:
        scm.CloseServiceHandle(manager)


def registration(name):
    require_windows()
    name = product(name)
    service = _SERVICES[name]
    status = _service(service)
    instance = value(r"Instance Names\RS", name)
    result = {"name": name, "service": service, "installed": False, "status": status}
    if instance is None and status is None:
        return result
    if not status or not isinstance(instance, str) or instance.upper() != name:
        raise ValueError
    version = value(name + r"\MSSQLServer\CurrentVersion", "CurrentVersion")
    if not isinstance(version, str) or not re.fullmatch(
        r"[1-9][0-9](?:\.[0-9]{1,5}){2,3}", version
    ):
        raise ValueError
    if int(version.split(".")[0]) < 14:
        raise ValueError
    return dict(result, installed=True, version=version)


def fixed_path(raw, leaf):
    """Only canonical paths on local fixed volumes, with no redirection at any level."""
    if not isinstance(raw, str) or len(raw) > 250 or not re.fullmatch(
        r'[A-Za-z]:\\[^/:*?"<>|\x00-\x1f]+', raw
    ):
        raise ValueError
    path = PureWindowsPath(raw)
    if str(path) != raw or path.name.casefold() != leaf.casefold():
        raise ValueError
    reserved = getattr(ntpath, "isreserved", lambda p: PureWindowsPath(p).is_reserved())
    if any(p.endswith((".", " ")) or reserved(p) for p in path.parts[1:]):
        raise ValueError
    import win32file

    device = win32file.QueryDosDevice(path.drive).split("\0")[0]
    if not re.fullmatch(r"\\Device\\HarddiskVolume[0-9]+", device):
        raise ValueError
    if win32file.GetDriveType(path.anchor) != win32file.DRIVE_FIXED:
        raise ValueError
    current = PureWindowsPath(path.anchor)
    for component in path.parts[1:]:
        current /= component
        if win32file.GetFileAttributes(str(current)) & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT
            raise ValueError
    return str(path)
