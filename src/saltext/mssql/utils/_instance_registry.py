"""Local SQL client aliases and default directories. Only touch named REG_SZ values."""

import ntpath
import os
import re
from contextlib import contextmanager

from saltext.mssql.utils import _discovery
from saltext.mssql.utils._platform import require_windows

_ALIASES = r"SOFTWARE\Microsoft\MSSQLServer\Client\ConnectTo"
_NAMES = {"data": "DefaultData", "log": "DefaultLog", "backup": "BackupDirectory"}
_SERVER = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*(?:\\[a-zA-Z0-9_$-]+)?")


class Refusal(ValueError):
    """Fixed local validation or registry conflict diagnostic."""


def alias_keys(name):
    if not isinstance(name, str) or not _SERVER.fullmatch(name) or len(name) > 128:
        raise Refusal("Invalid SQL client alias")
    host = name.partition("\\")[0].lower().rstrip(".")
    if host in ("localhost", "localhost.localdomain") or host.startswith("127."):
        raise Refusal("Reserved local connection alias")
    machine = os.environ.get("PROCESSOR_ARCHITEW6432") or os.environ.get("PROCESSOR_ARCHITECTURE", "")
    views = ("64", "32") if machine.upper().endswith("64") else ("32",)
    return {view: (_ALIASES, name, view) for view in views}


def alias_target(server_name, protocol, tcp_port, use_dynamic_tcp_port):
    if not isinstance(server_name, str) or not _SERVER.fullmatch(server_name) or len(server_name) > 255:
        raise Refusal("Specify a server host or host\\instance")
    if type(use_dynamic_tcp_port) is not bool:
        raise Refusal("use_dynamic_tcp_port must be a boolean")
    host, _, instance = server_name.partition("\\")
    if str(protocol).upper() == "NP":
        if tcp_port is not None or use_dynamic_tcp_port:
            raise Refusal("TCP port options are incompatible with named pipes")
        prefix = "MSSQL$" + instance + "\\" if instance else ""
        return rf"DBNMPNTW,\\{host}\PIPE\{prefix}sql\query"
    if str(protocol).upper() != "TCP":
        raise Refusal("protocol must be TCP or NP")
    if use_dynamic_tcp_port:
        if tcp_port is not None:
            raise Refusal("Omit tcp_port for dynamic TCP")
        return f"DBMSSOCN,{server_name}"
    port = 1433 if tcp_port is None else tcp_port
    if type(port) is not int or not 1 <= port <= 65535:
        raise Refusal("tcp_port must be an integer from 1 to 65535")
    return f"DBMSSOCN,{server_name},{port}"


def alias_settings(views):
    """Project only a single canonical, round-trippable target across all views."""
    distinct = {v.casefold() if v is not None else None for v in views.values()}
    if len(distinct) != 1:
        return {"conflict": True}
    result = {"conflict": False}
    raw = next(iter(views.values()))
    if raw is None:
        return result
    parts = raw.split(",")
    if parts[0].upper() == "DBMSSOCN" and len(parts) in (2, 3):
        settings = {"server_name": parts[1], "protocol": "TCP"}
        if len(parts) == 2:
            settings["use_dynamic_tcp_port"] = True
        elif re.fullmatch(r"[1-9][0-9]{0,4}", parts[2]):
            settings["tcp_port"] = int(parts[2])
        else:
            return result
    else:
        pipe = re.fullmatch(r"DBNMPNTW,\\\\([^\\]+)\\PIPE\\(?:MSSQL\$([^\\]+)\\)?sql\\query", raw, re.I)
        if not pipe:
            return result
        host, instance = pipe.groups()
        settings = {"server_name": host + ("\\" + instance if instance else ""), "protocol": "NP"}
    try:
        target = alias_target(settings["server_name"], settings["protocol"], settings.get("tcp_port"),
                              settings.get("use_dynamic_tcp_port", False))
    except Refusal:
        return result
    if target.casefold() == raw.casefold():
        result["settings"] = settings
    return result


def location_key(instance, location_type):
    kind = str(location_type).lower()
    if kind not in _NAMES:
        raise Refusal("location_type must be Data, Log or Backup")
    ident = _discovery.validate_instance_id(instance.get("instance_id"))
    return (rf"SOFTWARE\Microsoft\Microsoft SQL Server\{ident}\MSSQLServer", _NAMES[kind], "64",
            instance["name"], ident)


def directory(path):
    if not isinstance(path, str) or not re.fullmatch(r'[A-Za-z]:[\\/][^:*?"<>|\x00-\x1f]*', path):
        raise Refusal("An absolute local Windows directory is required")
    parts = re.split(r"[\\/]", path[3:])
    if any(part.endswith((" ", ".")) for part in parts):
        raise Refusal("Ambiguous directory component")
    path = ntpath.normpath(path)
    if not os.path.isdir(path):
        raise Refusal("Create the target directory and set SQL Server service permissions first")
    return path


@contextmanager
def _key(spec, write=False, create=False):
    require_windows()
    import winreg

    path, _, view = spec[:3]
    access = winreg.KEY_QUERY_VALUE | (winreg.KEY_WOW64_64KEY if view == "64" else winreg.KEY_WOW64_32KEY)
    if write:
        access |= winreg.KEY_SET_VALUE
    opener = winreg.CreateKeyEx if create else winreg.OpenKey
    with opener(winreg.HKEY_LOCAL_MACHINE, path, 0, access) as key:
        yield key


def _value(key, name):
    import winreg

    try:
        value, kind = winreg.QueryValueEx(key, name)
    except FileNotFoundError:
        return None
    if kind != winreg.REG_SZ:
        raise Refusal("Refusing to overwrite an unexpected registry value type")
    return value


def _check_registration(spec):
    if spec[0] == _ALIASES:
        return
    name, ident = spec[3:]
    matches = [row["instance_id"].casefold() for row in _discovery.discover_instances()
               if row["name"].casefold() == name.casefold()]
    if matches != [ident.casefold()]:
        raise Refusal("SQL Server instance registration changed during planning")


def read(spec):
    try:
        with _key(spec) as key:
            value = _value(key, spec[1])
            _check_registration(spec)
            return value
    except FileNotFoundError:
        if spec[0] == _ALIASES:
            return None
        raise


def replace(spec, old, new):
    """Check the previous value again on the handle used to write."""
    require_windows()
    import winreg

    create = spec[0] == _ALIASES and old is None and new is not None
    with _key(spec, write=True, create=create) as key:
        if _value(key, spec[1]) != old:
            raise Refusal("Registry value changed during planning")
        _check_registration(spec)
        if new is None:
            winreg.DeleteValue(key, spec[1])
        else:
            winreg.SetValueEx(key, spec[1], 0, winreg.REG_SZ, new)


def check_access(keys, changes):
    """Check all targeted views before the first write, including during preview."""
    for label in changes:
        spec = keys[label]
        try:
            with _key(spec, write=True):
                pass
        except FileNotFoundError:
            if spec[0] != _ALIASES or changes[label]["old"] is not None:
                raise
            import winreg

            view = winreg.KEY_WOW64_64KEY if spec[2] == "64" else winreg.KEY_WOW64_32KEY
            parent = ntpath.dirname(spec[0])
            while parent:
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, parent, 0,
                                        winreg.KEY_CREATE_SUB_KEY | view):
                        break
                except FileNotFoundError:
                    parent = ntpath.dirname(parent)
            else:
                raise PermissionError("Unable to create the SQL client alias registry key") from None


def apply(keys, changes):
    written = []
    try:
        for label, change in changes.items():
            replace(keys[label], change["old"], change["new"])
            written.append(label)
            if read(keys[label]) != change["new"]:
                raise Refusal("Registry verification failed")
    except Exception as exc:
        failed = []
        for label in reversed(written):
            change = changes[label]
            try:
                replace(keys[label], change["new"], change["old"])
                if read(keys[label]) != change["old"]:
                    failed.append(label)
            except Exception:
                failed.append(label)
        if failed:
            raise Refusal(f"Check registry values after incomplete rollback: {failed}") from exc
        raise
