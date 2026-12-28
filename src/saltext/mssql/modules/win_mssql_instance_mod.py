"""Local SQL client aliases, default directories and persistent service trace flags."""

import ntpath
import re
from contextlib import closing

from saltext.mssql.utils import _instance_registry as _registry
from saltext.mssql.utils import _startup
from saltext.mssql.utils import _startup_parameters as _params
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._discovery import discover_instances
from saltext.mssql.utils._platform import is_windows
from saltext.mssql.utils._sql import execute_query

__virtualname__ = "win_mssql_instance"


def __virtual__():
    if not is_windows():
        return False, "win_mssql_instance requires a Windows Minion"
    return __virtualname__


def _instance(name, startup=False):
    matches = [item for item in discover_instances() if item["name"].casefold() == name.casefold()]
    if len(matches) != 1:
        raise _registry.Refusal("Specify a discovered local SQL instance")
    with closing(connect(name, __pillar__, 10, "master")) as conn:
        rows = execute_query(
            conn,
            """SELECT CAST(SERVERPROPERTY('ProductMajorVersion') AS int) AS major,
                      CAST(SERVERPROPERTY('EngineEdition') AS int) AS engine,
                      CAST(SERVERPROPERTY('IsClustered') AS int) AS [clustered],
                      ISNULL(CAST(SERVERPROPERTY('InstanceName') AS nvarchar(128)),
                             N'MSSQLSERVER') AS instance_name""",
        )["rows"]
        if startup:
            active = execute_query(conn, _params.ACTIVE)["rows"]
            if len(active) != 1:
                raise _registry.Refusal("Cannot verify active SQL startup files")
    if len(rows) != 1 or rows[0]["instance_name"].casefold() != name.casefold():
        raise _registry.Refusal("ODBC and local service instance names differ")
    caps = rows[0]
    if (caps["major"] or 0) < 11 or caps["engine"] not in (2, 3, 4) or caps["clustered"] != 0:
        raise _registry.Refusal("Requires a standalone SQL Server 2012 or later instance")
    if startup:
        return matches[0], active[0]
    return matches[0]


def _guard(confirm, test):
    if type(test) is not bool or type(confirm) is not bool or not (test or confirm is True):
        raise _registry.Refusal("Use test=True or confirm=True")


def _finish(changes, test, restart=False):
    if not changes:
        comment = "Configuration already matches"
    elif test:
        comment = "Would change local configuration"
    else:
        comment = "Verified local configuration"
    result = {"result": None if changes and test else True, "changes": changes, "comment": comment}
    if changes and restart:
        result["restart_required"] = True
        result["comment"] += ". Schedule a SQL Server restart to activate the change"
    return result


def _failure(exc):
    if isinstance(exc, (str, _params.Refusal, _startup.Refusal, _registry.Refusal)):
        message = str(exc)
    elif isinstance(exc, PermissionError):
        message = "Local configuration access or write denied"
    else:
        message = "Cannot verify local SQL configuration; inspect before retrying or restarting"
    return {"result": False, "changes": {}, "error": message}


def _alias_settings(values):
    if not values or not all(values.values()) or len({v.casefold() for v in values.values()}) != 1:
        return None
    value = next(iter(values.values()))
    tcp = re.fullmatch(r"DBMSSOCN,([^,]+)(?:,([1-9][0-9]{0,4}))?", value, re.I)
    pipe = re.fullmatch(r"DBNMPNTW,\\\\([^\\]+)\\PIPE\\(?:MSSQL\$([^\\]+)\\)?sql\\query", value, re.I)
    if tcp:
        server, port = tcp.groups()
        settings = dict(server_name=server, protocol="TCP", tcp_port=int(port) if port else None,
                        use_dynamic_tcp_port=port is None)
    elif pipe:
        host, instance = pipe.groups()
        server = host + "\\" + instance if instance else host
        settings = dict(server_name=server, protocol="NP", tcp_port=None, use_dynamic_tcp_port=False)
    else:
        return None
    try:
        if _registry.alias_target(**settings).casefold() == value.casefold():
            return {k: v for k, v in settings.items() if v is not None}
    except ValueError:
        pass
    return None


def alias_info(name, include_settings=False):
    """
    Return raw views and conflict, with settings only for one recognized target.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_instance.alias_info ERP
    """
    try:
        if type(include_settings) is not bool:
            return {"result": False, "error": "include_settings must be boolean"}
        values = {view: _registry.read(key) for view, key in _registry.alias_keys(name).items()}
        result = {"result": True, "views": values, **_registry.alias_settings(values)}
        if include_settings and "settings" not in result:
            result.update(settings=None, reason="Missing, divergent or unsupported alias views")
        return result
    except Exception:
        return {"result": False, "error": "Cannot read local alias views"}


def manage_alias(
    name, server_name=None, protocol="TCP", tcp_port=None, use_dynamic_tcp_port=False,
    ensure="present", allow_drop=False, confirm=False, test=False,
):
    """
    Manage only the local client registry. Never connect to the alias target.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_instance.manage_alias ERP server_name=SQL01 test=True
    """
    try:
        _guard(confirm, test)
        if type(allow_drop) is not bool:
            raise _registry.Refusal("allow_drop must be a boolean")
        keys = _registry.alias_keys(name)
        if ensure == "present":
            new = _registry.alias_target(server_name, protocol, tcp_port, use_dynamic_tcp_port)
        elif ensure == "absent" and allow_drop is True:
            new = None
        else:
            raise _registry.Refusal("Use present or absent with allow_drop=True")
        changes = {}
        for label, key in keys.items():
            old = _registry.read(key)
            if old is not None and not old.upper().startswith(("DBMSSOCN,", "DBNMPNTW,")):
                raise _registry.Refusal("Unrecognized client alias format")
            if old != new and (not old or not new or old.casefold() != new.casefold()):
                changes[label] = {"old": old, "new": new}
        _registry.check_access(keys, changes)
        if not test:
            _registry.apply(keys, changes)
        return _finish(changes, test)
    except Exception as exc:
        return _failure(exc)


def location_info(location_type, instance_name="MSSQLSERVER"):
    """
    Return the configured directory override. An absent value means inherited defaults.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_instance.location_info Data
    """
    try:
        key = _registry.location_key(_instance(instance_name), location_type)
        path = _registry.read(key)
        result = {"result": True, "path": path, "inherited": path is None}
        if path is not None:
            try:
                result["settings"] = {"path": _registry.directory(path)}
            except _registry.Refusal:
                pass  # The configured override can point to an unavailable directory.
        return result
    except Exception as exc:
        return _failure(exc)


def manage_location(location_type, path, instance_name="MSSQLSERVER", confirm=False, test=False):
    r"""
    Set an existing default directory without moving files or restarting the service.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_instance.manage_location Log 'D:\SQL\Logs' test=True
    """
    try:
        _guard(confirm, test)
        path = _registry.directory(path)
        key = _registry.location_key(_instance(instance_name), location_type)
        old = _registry.read(key)
        changes = {}
        if not old or ntpath.normcase(ntpath.normpath(old)) != ntpath.normcase(path):
            changes[key[1]] = {"old": old, "new": path}
            keys = {key[1]: key}
            _registry.check_access(keys, changes)
            if not test:
                _registry.apply(keys, changes)
        return _finish(changes, test, restart=key[1] != "BackupDirectory")
    except Exception as exc:
        return _failure(exc)


def trace_flags(instance_name="MSSQLSERVER"):
    """
    Read configured flags. Empty settings use clear_all, never allow_remove.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_instance.trace_flags
    """
    try:
        raw = _startup.parameters(_instance(instance_name)["service_name"])
        flags = _startup.flags(raw)
        return {"result": True, "flags": flags,
                "settings": {"flags": flags} if flags else {"clear_all": True}}
    except Exception as exc:
        return _failure(exc)


def manage_trace_flags(
    instance_name="MSSQLSERVER", flags=None, include=None, exclude=None, clear_all=False,
    allow_remove=False, confirm=False, test=False,
):
    """
    Reconcile unique integers 1..2147483647, preserving other startup options.
    Use clear_all rather than flags=[]; removal requires allow_remove=True.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_instance.manage_trace_flags include='[3226]' test=True
    """
    try:
        _guard(confirm, test)
        service = _instance(instance_name)["service_name"]
        old = _startup.parameters(service)
        new, changes = _startup.plan(old, flags, include, exclude, clear_all, allow_remove)
        if changes and not test:
            if _startup.parameters(service, old, new) != new:
                raise _registry.Refusal("Verify the WMI startup parameters before restarting SQL Server")
        return _finish(changes, test, restart=True)
    except Exception as exc:
        return _failure(exc)


def _startup_snapshot(instance_name):
    instance, active = _instance(instance_name, startup=True)
    service = _params.service(instance, active)
    raw = _startup.parameters(service)
    return instance, service, raw, _params.inspect(raw, active)


def startup_parameters(instance_name="MSSQLSERVER"):
    """
    Return configured trace_flags (-T), internal_trace_flags (-t), master_data,
    master_log and error_log. Require unambiguous WMI layout and active local
    files on a running standalone instance. Opaque arguments are not returned.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_instance.startup_parameters instance_name=ERP
    """
    try:
        current = _startup_snapshot(instance_name)[3]
        settings = {k: current[k] for k in ("trace_flags", "internal_trace_flags")}
        return dict(result=True, settings=settings, **current)
    except Exception:
        return _failure("Cannot verify local SQL service, startup layout or active files")


def manage_startup_parameters(
    instance_name="MSSQLSERVER", trace_flags=None, internal_trace_flags=None,
    allow_remove=False, confirm=False, test=False,
):
    """
    Reconcile only explicit exact lists of positive integers (-T and -t).
    Omission preserves a family. Removal, including an explicit empty list,
    requires allow_remove=True. Verify flag support with Microsoft before use.
    No arbitrary switches, file changes or restart. Require the active local
    files and service identity. Use test=True to preview or confirm=True to
    write. Return result, changes and a restart notice only for differences.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_instance.manage_startup_parameters instance_name=ERP trace_flags='[3226]' test=True
    """
    try:
        _guard(confirm, test)
    except ValueError as exc:
        return _failure(exc)
    try:
        before = _startup_snapshot(instance_name)
        _, service, raw, current = before
        new, changes = _params.plan(raw, current, trace_flags, internal_trace_flags, allow_remove)
        if changes and not test:
            if _startup_snapshot(instance_name) != before:
                return _failure("SQL service or startup parameters changed during preflight")
            if _startup.parameters(service, raw, new) != new:
                return _failure("WMI readback mismatch; inspect startup parameters before restarting")
        return _finish(changes, test, restart=True)
    except _params.Refusal as exc:
        return _failure(exc)
    except Exception:
        return _failure("Check SQL service identity, active files and WMI settings before retrying or restarting")