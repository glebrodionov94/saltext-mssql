"""Local standalone SQL Server Reporting Services and Power BI Report Server."""

import re
from contextlib import closing

from saltext.mssql.utils import _reporting as _rs
from saltext.mssql.utils import _reporting_provider as _provider
from saltext.mssql.utils._connection import InvalidProfile, connect
from saltext.mssql.utils._odbc import ODBCError
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_reporting"


def __virtual__():
    if not is_windows():
        return False, "Reporting Services requires a Windows Minion"
    return __virtualname__


def _guard(test, confirm):
    if type(test) is not bool or not (test or confirm is True):
        raise _rs.Refusal("Use test=True or confirm=True")


def _fail(exc, completed=None):
    if isinstance(exc, (_provider.ProviderError, _rs.Refusal, InvalidProfile, ODBCError)):
        message = str(exc)
    else:
        message = "Report server operation failed. Inspect the host before retrying"
    return {"result": False, "changes": {"completed": completed} if completed else {},
            "error": message}


def _noop():
    return {"result": True, "changes": {}, "comment": "Report server configuration already matches"}


def _change(test, changes, message):
    return {"result": None if test else True, "changes": changes, "comment": message}


def info(name="SSRS", configuration=False):
    """
    Read standalone installation status or the running WMI configuration.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_reporting.info SSRS configuration=True
    """
    try:
        name = _rs.product(name)
        data = _provider.run(name, "inventory")
        if data["installed"] and configuration:
            data["configuration"] = _provider.run(name, "read", check_ssl=True)["state"]
        return {"result": True, **data}
    except Exception as exc:
        return _fail(exc)


def install(
    name, media_path, sha256, edition, accept_license=False, confirm=False, test=False,
):
    r"""
    Install a missing standalone report server from approved local Microsoft media.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_reporting.info PBIRS
        salt-call --local win_mssql_reporting.install SSRS 'C:\Media\SQLServerReportingServices.exe' "$SHA256" Developer accept_license=True test=True
    """
    completed = []
    try:
        _guard(test, confirm)
        name = _rs.product(name)
        current = _provider.run(name, "inventory")
        if current["installed"]:
            return _noop()
        if not current["admin"]:
            raise _rs.Refusal("Administrator rights are required for installation")
        options = _rs.media(name, media_path, sha256, edition, accept_license)
        changes = {"installed": {"old": False, "new": True}, "edition": edition}
        if test:
            if _provider.run(name, "media", **options).get("validated") is not True:
                raise _provider.ProviderError("Installer verification failed")
            return _change(True, changes, f"Would install {name} without an automatic reboot")
        code = _provider.run(name, "install", **options)["exit_code"]
        if code not in (0, 3010):
            raise _provider.ProviderError(f"Report server setup exited with code {code}. Inspect setup logs")
        completed.append("setup")
        if not _provider.run(name, "inventory")["installed"]:
            raise _provider.ProviderError("Setup finished but the service and registration were not verified")
        result = _change(False, changes, f"Verified installation of {name}")
        if code == 3010:
            result.update(restart_required=True, comment="Setup requires a Windows reboot")
        return result
    except Exception as exc:
        return _fail(exc, completed)


def manage(
    name, report_server_directory=None, reports_directory=None, report_server_urls=None,
    reports_urls=None, use_ssl=None, allow_disable=False, allow_wildcard=False,
    confirm=False, test=False,
):
    """
    Configure native web directories, additive URL reservations and HTTPS enforcement.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_reporting.manage SSRS reports_directory=Reports test=True
    """
    completed = []
    try:
        _guard(test, confirm)
        name = _rs.product(name)
        args = (report_server_directory, reports_directory, report_server_urls, reports_urls,
                use_ssl, allow_disable, allow_wildcard)
        before = _provider.run(name, "read", check_ssl=use_ssl is True)
        steps = _rs.plan(before["state"], *args)
        if not steps:
            return _noop()
        if not before["admin"]:
            raise _rs.Refusal("Configuration requires local administrator rights")
        changes = {"operations": [{"method": m, "application": a, "value": v} for m, a, v in steps]}
        if not test:
            for index, operation in enumerate(changes["operations"]):
                response = _provider.run(name, "change", revision=before["revision"],
                                         check_ssl=use_ssl is True, **operation)
                if response.get("written") is not True:
                    raise _provider.ProviderError("Report server did not acknowledge the change")
                completed.append(operation)
                before = _provider.run(name, "read", check_ssl=use_ssl is True)
                if _rs.plan(before["state"], *args) != steps[index + 1:]:
                    raise _provider.ProviderError("Unexpected report server configuration. Inspect URL reservations")
        result = _change(test, changes, "Would configure report server" if test else "Verified WMI settings")
        result["restart_required"] = True
        result["comment"] += ". Schedule a controlled report service restart"
        return result
    except Exception as exc:
        return _fail(exc, completed)


def create_catalog(
    name, database="ReportServer", instance_name="MSSQLSERVER", confirm=False, test=False,
):
    """
    Create a fresh local catalog pair and bind the report service identity.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_reporting.create_catalog SSRS database=ReportServer test=True
    """
    completed = {}
    try:
        _guard(test, confirm)
        name = _rs.product(name)
        if not isinstance(database, str) or not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,99}", database):
            raise _rs.Refusal("Use a simple new catalog name")
        if not isinstance(instance_name, str) or not re.fullmatch(r"[\w$-]{1,16}", instance_name):
            raise _rs.Refusal("Specify a local SQL instance name")
        before = _provider.run(name, "read")
        state = before["state"]
        with closing(connect(instance_name, __pillar__, 30, "master")) as conn:
            server, existing = _rs.catalog_target(conn, instance_name, database)
            if state["database"] or state["initialized"] or state["database_server"]:
                if (state["database"] == database and _rs.bound_to(state, server)
                        and all(existing)):
                    return _noop()
                raise _rs.Refusal("Refusing to replace an existing report server catalog connection")
            if any(existing):
                raise _rs.Refusal("Refusing to adopt or overwrite existing catalog or TempDB databases")
            if not before["admin"] or not state["identity"]:
                raise _rs.Refusal("Requires local administrator rights and a report service identity")
            request = dict(revision=before["revision"], database=database)
            generated = _provider.run(name, "scripts", **request)
            scripts = [(key, _rs.batches(generated[key])) for key in ("creation", "rights")]
            if not all(batches for _, batches in scripts):
                raise _rs.Refusal("Expected both database creation and permissions scripts")
            changes = {"catalog": database, "server": server, "identity": state["identity"]}
            if test:
                return _change(True, changes, "Would create and bind a new local report server catalog")
            if _rs.catalog_target(conn, instance_name, database) != (server, existing):
                raise _provider.ProviderError("Catalog metadata changed during planning")
            _rs.execute_batches(conn, scripts, completed)
            if _rs.catalog_target(conn, instance_name, database) != (server, (True, True)):
                raise _provider.ProviderError("Catalog and temporary database creation did not converge")
            if not _provider.run(name, "bind", server=server, **request).get("written"):
                raise _provider.ProviderError("Catalog binding was not acknowledged")
            completed["binding"] = True
            after = _provider.run(name, "read")["state"]
            if after["database"] != database or not _rs.bound_to(after, server):
                raise _provider.ProviderError("Catalog binding verification failed")
            result = _change(False, changes, "Verified catalog binding. Restart and check initialization")
            result["restart_required"] = True
            return result
    except Exception as exc:
        return _fail(exc, completed)
