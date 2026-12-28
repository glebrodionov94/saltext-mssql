"""Local SQL client aliases, default directories and persistent service trace flags."""

import ntpath
from contextlib import closing

from saltext.mssql.utils import _instance_registry as _registry
from saltext.mssql.utils import _startup, _operation
from saltext.mssql.utils._connection import _local_server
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
    status = ("planned" if test else "applied") if changes else "noop"
    if changes and restart:
        comment += ". Schedule a SQL Server restart to activate the change"
        return _operation.outcome(status, comment, changes, restart_required=True)
    return _operation.outcome(status, comment, changes)


def _message(exc):
    if isinstance(exc, (_params.Refusal, _startup.Refusal, _registry.Refusal)):
        return str(exc)
    if isinstance(exc, PermissionError):
        return "Local configuration access or write denied"
    return "Cannot verify local SQL configuration; inspect before retrying or restarting"


def _failure(exc, attempted=False):
    return _operation.outcome("uncertain" if attempted else "failed", _message(exc),
                              stage="write_or_verify" if attempted else "preflight",
                              code="access_denied" if isinstance(exc, PermissionError) else "instance_failed")


def _item(identity, scope, settings, state):
    return {"result": True, "exists": True, "item": {
        "id": identity, "scope": scope, "settings": settings, "state": state,
    }}


def _settings(settings, allowed):
    if (not isinstance(settings, dict) or not settings or settings.keys() - allowed
            or None in settings.values()):
        raise _registry.Refusal("Specify only supported non-null settings")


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
        if all(value is None for value in values.values()):
            return {"result": True, "exists": False, "item": None}
        parsed = _registry.alias_settings(values)
        return _item({"name": name}, {}, parsed.get("settings", {}),
                     {"views": values, "conflict": parsed["conflict"]})
    except Exception as exc:
        return {"result": False, "error": _message(exc)}


def manage_alias(
    name, settings=None, ensure="present", allow_drop=False, confirm=False, test=False,
):
    """
    Manage only the local client registry. Never connect to the alias target.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_instance.manage_alias name=ERP settings='{"server_name": "SQL01"}' test=True
    """
    attempted = False
    try:
        _guard(confirm, test)
        if type(allow_drop) is not bool:
            raise _registry.Refusal("allow_drop must be a boolean")
        keys = _registry.alias_keys(name)
        if ensure == "present":
            _settings(settings, {"server_name", "protocol", "tcp_port", "use_dynamic_tcp_port"})
            new = _registry.alias_target(settings.get("server_name"), settings.get("protocol", "TCP"),
                                         settings.get("tcp_port"), settings.get("use_dynamic_tcp_port", False))
        elif ensure == "absent" and allow_drop is True and settings is None:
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
        if changes and not test:
            attempted = True
            _registry.apply(keys, changes)
        return _finish(changes, test)
    except Exception as exc:
        return _failure(exc, attempted)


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
        settings = {}
        if path is not None:
            try:
                settings = {"path": _registry.directory(path)}
            except _registry.Refusal:
                pass  # The configured override can point to an unavailable directory.
        return _item({"location_type": location_type}, {"instance_name": instance_name},
                     settings, {"path": path, "inherited": path is None})
    except Exception as exc:
        return {"result": False, "error": _message(exc)}


def manage_location(location_type, path, instance_name="MSSQLSERVER", confirm=False, test=False):
    r"""
    Set an existing default directory without moving files or restarting the service.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_instance.manage_location Log 'D:\SQL\Logs' test=True
    """
    attempted = False
    try:
        _guard(confirm, test)
        path = _registry.directory(path)
        key = _registry.location_key(_instance(instance_name), location_type)
        old = _registry.read(key)
        changes = {}
        if not old or ntpath.normcase(ntpath.normpath(old)) != ntpath.normcase(path):
            changes["path"] = {"old": old, "new": path}
            keys = {"path": key}
            _registry.check_access(keys, changes)
            if not test:
                attempted = True
                _registry.apply(keys, changes)
        return _finish(changes, test, restart=key[1] != "BackupDirectory")
    except Exception as exc:
        return _failure(exc, attempted)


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
        return _item({}, {"instance_name": instance_name},
                     {"flags": flags} if flags else {"clear_all": True}, {"flags": flags})
    except Exception as exc:
        return {"result": False, "error": _message(exc)}


def manage_trace_flags(
    instance_name="MSSQLSERVER", settings=None,
    allow_remove=False, confirm=False, test=False,
):
    """
    Reconcile unique integers 1..2147483647, preserving other startup options.
    Use clear_all rather than flags=[]; removal requires allow_remove=True.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_instance.manage_trace_flags settings='{"include": [3226]}' test=True
    """
    attempted = False
    try:
        _guard(confirm, test)
        _settings(settings, {"flags", "include", "exclude", "clear_all"})
        args = (settings.get("flags"), settings.get("include"), settings.get("exclude"),
                settings.get("clear_all", False), allow_remove)
        _startup.validate(*args)
        service = _instance(instance_name)["service_name"]
        old = _startup.parameters(service)
        new, changes = _startup.plan(old, *args)
        if changes and not test:
            attempted = True
            if _startup.parameters(service, old, new) != new:
                raise _registry.Refusal("Verify the WMI startup parameters before restarting SQL Server")
        return _finish(changes, test, restart=True)
    except Exception as exc:
        return _failure(exc, attempted)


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
        return _item({}, {"instance_name": instance_name}, settings,
                     {k: current[k] for k in _params.FILES.values()})
    except Exception:
        return {"result": False, "error": "Cannot verify local SQL service, startup layout or active files"}


def manage_startup_parameters(
    instance_name="MSSQLSERVER", settings=None,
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

        salt-call --local win_mssql_instance.manage_startup_parameters instance_name=ERP settings='{"trace_flags": [3226]}' test=True
    """
    attempted = False
    try:
        _guard(confirm, test)
        _settings(settings, {"trace_flags", "internal_trace_flags"})
        if type(allow_remove) is not bool:
            raise _registry.Refusal("allow_remove must be a boolean")
        for flags in settings.values():
            if flags != []:
                _startup._numbers(flags)
        before = _startup_snapshot(instance_name)
        _, service, raw, current = before
        new, changes = _params.plan(raw, current, settings.get("trace_flags"),
                                    settings.get("internal_trace_flags"), allow_remove)
        if changes and not test:
            if _startup_snapshot(instance_name) != before:
                raise _registry.Refusal("SQL service or startup parameters changed during preflight")
            attempted = True
            if _startup.parameters(service, raw, new) != new:
                raise _registry.Refusal("WMI readback mismatch; inspect startup parameters before restarting")
        return _finish(changes, test, restart=True)
    except Exception as exc:
        return _failure(exc, attempted)


def manage_service(instance_name, runtime_state, timeout=60, allow_stop=False, confirm=False, test=False):
    """Plan or verify a stable running/stopped local engine service, not SQL readiness.

    Stopping requires allow_stop=True even for a preview or no-op. Use a
    timeout of at least five seconds. Never restart or retry implicitly.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_instance.manage_service instance_name=ERP runtime_state=running test=True
    """
    attempted = False
    try:
        _guard(confirm, test)
        if runtime_state not in ("running", "stopped") or type(allow_stop) is not bool:
            raise _registry.Refusal("Specify running or stopped and a boolean allow_stop")
        if runtime_state == "stopped" and not allow_stop:
            raise _registry.Refusal("Stopping SQL Server is disruptive. Set allow_stop=True explicitly.")
        if type(timeout) is not int or timeout < 5:
            raise _registry.Refusal("Require integer timeout of at least 5 seconds")
        _local_server(instance_name)
        read = __salt__["win_mssql_windows.service_status"]
        current = read(instance_name)
        old = current.get("state")
        if current.get("result") is not True or old not in ("running", "stopped"):
            raise _registry.Refusal("Cannot verify a stable SQL Server service state")
        if old == runtime_state:
            return _operation.outcome("noop", f"SQL Server service is already {runtime_state}")
        changes = {"runtime_state": {"old": old, "new": runtime_state}}
        if test:
            return _operation.outcome("planned", f"SQL Server service would be {runtime_state}", changes)
        action = "start" if runtime_state == "running" else "stop"
        attempted = True
        result = __salt__["win_mssql_windows.service_control"](
            instance_name, action=action, confirm=True, timeout=timeout
        )
        if result.get("result") is not True or result.get("output") not in ([], [action]):
            raise _registry.Refusal("SQL Server service control failed; inspect before retrying")
        final = read(instance_name)
        if final.get("result") is not True or final.get("state") != runtime_state:
            raise _registry.Refusal("Cannot verify SQL Server service after control")
        if not result["output"]:
            return _operation.outcome("noop", f"SQL Server service is already {runtime_state}")
        return _operation.outcome("applied", f"SQL Server service is now {runtime_state}", changes)
    except Exception as exc:
        return _failure(exc, attempted)
