"""Local standalone SQL Server Reporting Services and Power BI Report Server."""

from contextlib import closing

from saltext.mssql.utils import _operation
from saltext.mssql.utils import _reporting as _rs
from saltext.mssql.utils import _reporting_provider as _provider
from saltext.mssql.utils import _rs_web
from saltext.mssql.utils._connection import InvalidProfile, connect
from saltext.mssql.utils._odbc import ODBCError
from saltext.mssql.utils._platform import is_windows
from saltext.mssql.utils._rs_catalog_provider import valid_target as _valid_target

__virtualname__ = "win_mssql_reporting"


def __virtual__():
    if not is_windows():
        return False, "Reporting Services requires a Windows Minion"
    return __virtualname__


def _guard(test, confirm):
    if type(confirm) is not bool or type(test) is not bool or not (test or confirm is True):
        raise _rs.Refusal("Use test=True or confirm=True")


def _fail(exc, completed=None, acknowledged=None):
    if isinstance(exc, (_provider.ProviderError, _rs.Refusal, InvalidProfile, ODBCError)):
        message = str(exc)
    else:
        message = "Report server operation failed. Inspect the host before retrying"
    if completed:
        result = _operation.outcome("partial", message, completed, stage="verification")
    elif acknowledged is not None:
        result = _operation.outcome("uncertain", message, stage="write_or_readback")
    else:
        invalid = isinstance(exc, _rs.Refusal)
        result = _operation.outcome("failed", message, code="refused" if invalid else "inspection_failed",
                                    stage="validation" if invalid else "inspection")
    if acknowledged is not None:
        result.update(acknowledged=acknowledged, readback="unknown")
    return result


def _activation(result, target="service", recommended=True, pending=None):
    result["activation"] = dict(target=target, recommended=recommended, pending=pending)
    if recommended:
        result["restart_required"] = True
    return result


def _noop():
    return _operation.outcome("noop", "Report server configuration already matches")


def _change(test, changes, message):
    return _operation.outcome("planned" if test else "applied", message, changes)


def info(name="SSRS", configuration=False):
    """
    Return result, exists and item (None if absent). With configuration=True,
    item.state.configuration retains native values; pass nonempty item.settings
    to manage. SSL enforcement and consent are never inferred.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_reporting.info SSRS configuration=True
    """
    try:
        name = _rs.product(name)
        if type(configuration) is not bool:
            raise _rs.Refusal("configuration must be a boolean")
        data = _provider.run(name, "inventory")
        if not data["installed"]:
            return dict(result=True, exists=False, item=None, metadata=data)
        settings = {}
        if configuration:
            data = dict(data, configuration=_provider.run(name, "read", check_ssl=True)["state"])
            settings = _rs.settings(data["configuration"])
        return _rs.item(name, data, settings)
    except Exception as exc:
        return _fail(exc)


def install(
    name, media_path, sha256, edition, accept_license=False, confirm=False, test=False,
):
    r"""
    Install a missing standalone report server from protected local Microsoft media.
    Preview checks media; apply verifies registration, not edition. A 3010
    exit signals a Windows reboot even if registration verification fails.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_reporting.info PBIRS
        salt-call --local win_mssql_reporting.install SSRS 'C:\Media\SQLServerReportingServices.exe' "$SHA256" Developer accept_license=True test=True
    """
    acknowledged = None
    code = None
    try:
        _guard(test, confirm)
        name = _rs.product(name)
        current = _provider.run(name, "inventory")
        if current["installed"]:
            return _activation(_noop(), "windows", False)
        if not current["admin"]:
            raise _rs.Refusal("Administrator rights are required for installation")
        options = _rs.media(name, media_path, sha256, edition, accept_license)
        changes = {"installed": {"old": False, "new": True}}
        if test:
            if _provider.run(name, "media", **options).get("validated") is not True:
                raise _provider.ProviderError("Installer verification failed")
            preview = _change(True, changes, f"Would install {name} without an automatic reboot")
            return _activation(dict(preview, requested_edition=edition), "windows", False)
        acknowledged = []
        code = _provider.run(name, "install", **options)["exit_code"]
        if code not in (0, 3010):
            raise _provider.ProviderError(f"Report server setup exited with code {code}. Inspect setup logs")
        acknowledged.append("setup")
        if not _provider.run(name, "inventory")["installed"]:
            raise _provider.ProviderError("Setup finished but the service and registration were not verified")
        result = _change(False, changes, f"Verified installation of {name}")
        result["requested_edition"] = edition
        if code == 3010:
            result.update(restart_required=True, comment="Setup requires a Windows reboot")
        return _activation(result, "windows", code == 3010, True if code == 3010 else None)
    except Exception as exc:
        failure = _fail(exc, acknowledged=acknowledged)
        return _activation(failure, "windows", True, True) if code == 3010 else failure


def manage(
    name, settings, allow_disable=False, allow_wildcard=False,
    confirm=False, test=False,
):
    """
    Configure native web directories, additive URL reservations and HTTPS enforcement.
    Require static IP reservations and eligible certificates to enforce SSL.
    Pass a nonempty settings mapping. Omit unmanaged keys; null is invalid.
    Preview returns status=planned with plan for drift, noop otherwise.
    Apply checks the full projection after each write.
    On failure changes contains only verified fields; never replay blindly.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_reporting.manage name=SSRS 'settings={"reports_directory":"Reports"}' test=True
    """
    acknowledged = None
    completed = {}
    verified = []
    try:
        _guard(test, confirm)
        name = _rs.product(name)
        if any(type(flag) is not bool for flag in (allow_disable, allow_wildcard)):
            raise _rs.Refusal("Use boolean consent flags")
        settings = _rs.web_arguments(settings, allow_disable)
        use_ssl = settings.get("use_ssl")
        before = _provider.run(name, "read", check_ssl=use_ssl is True)
        steps = _rs.plan(before["state"], settings, allow_wildcard)
        if use_ssl is True:
            _rs_web.check_enforcement(
                name, before["state"]["report_server_urls"] + list(settings.get("report_server_urls", ())),
                before["state"]["reports_urls"] + list(settings.get("reports_urls", ())),
            )
        if not steps:
            return _activation(_noop(), recommended=False)
        if not before["admin"]:
            raise _rs.Refusal("Configuration requires local administrator rights")
        initial = before["state"]
        operations = [{"method": m, "application": a, "value": v} for m, a, v in steps]
        if test:
            desired = initial
            for operation in operations:
                desired = _rs.expected(desired, operation)
            changes = _rs.web_delta(initial, desired)
        else:
            for index, operation in enumerate(operations):
                expected = _rs.expected(before["state"], operation)
                if operation["method"] == "SetSecureConnectionLevel" and use_ssl is True:
                    _rs_web.check_enforcement(name, expected["report_server_urls"], expected["reports_urls"])
                acknowledged = []
                response = _provider.run(name, "change", revision=before["revision"],
                                         check_ssl=use_ssl is True, **operation)
                if response.get("written") is not True:
                    raise _provider.ProviderError("Report server did not acknowledge the change")
                acknowledged.append(operation)
                before = _provider.run(name, "read", check_ssl=use_ssl is True)
                if (_rs.projection(before["state"]) != _rs.projection(expected)
                        or _rs.plan(before["state"], settings, allow_wildcard) != steps[index + 1:]):
                    raise _provider.ProviderError("Unexpected report server configuration. Inspect URL reservations")
                verified.append(operation)
                completed = _rs.web_delta(initial, before["state"])
                acknowledged = None
            changes = completed
        result = _change(test, changes, "Would configure report server" if test else "Verified WMI settings")
        result["operations"] = operations
        result["comment"] += ". Schedule a controlled report service restart"
        return _activation(result)
    except Exception as exc:
        failure = _fail(exc, completed, acknowledged)
        if completed:
            failure["operations"] = verified
            _activation(failure)
        return failure


def create_catalog(
    name, database="ReportServer", instance_name="MSSQLSERVER", confirm=False, test=False,
):
    """
    Create a fresh local catalog pair and bind the report service identity.
    Preview generates scripts only. Check activation and initialization even
    on a matching pair. Acknowledged SQL batches are not proof of grants.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_reporting.create_catalog SSRS database=ReportServer test=True
    """
    acknowledged = None
    completed = {}
    target = None
    try:
        _guard(test, confirm)
        name = _rs.product(name)
        if not _valid_target(database, instance_name):
            raise _rs.Refusal("Provide simple local database and instance names")
        before = _provider.run(name, "read")
        state = before["state"]
        with closing(connect(instance_name, __pillar__, 30, "master")) as conn:
            server, existing = _rs.catalog_target(conn, instance_name, database)
            if state["database"] or state["initialized"] or state["database_server"]:
                if (state["database"] == database and _rs.bound_to(state, server)
                        and all(existing)):
                    return _activation(_noop(), recommended=not state["initialized"])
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
            target = {"database": database, "server": server, "identity": state["identity"]}
            changes = {"catalog_pair": {"old": False, "new": True},
                       "database": {"old": state["database"], "new": database},
                       "database_server": {"old": state["database_server"], "new": server}}
            if test:
                preview = _change(True, changes, "Would create and bind a new local report server catalog")
                return _activation(dict(preview, target=target))
            if _rs.catalog_target(conn, instance_name, database) != (server, existing):
                raise _provider.ProviderError("Catalog metadata changed during planning")
            acknowledged = {}
            _rs.execute_batches(conn, scripts, acknowledged)
            if _rs.catalog_target(conn, instance_name, database) != (server, (True, True)):
                raise _provider.ProviderError("Catalog and temporary database creation did not converge")
            completed["catalog_pair"] = {"old": False, "new": True}
            if _provider.run(name, "bind", server=server, **request).get("written") is not True:
                raise _provider.ProviderError("Catalog binding was not acknowledged")
            acknowledged["binding"] = True
            after = _provider.run(name, "read")["state"]
            if (after["database"] != database or not _rs.bound_to(after, server)
                    or any(after.get(k) != state.get(k) for k in ("installation_id", "identity", "version"))):
                raise _provider.ProviderError("Catalog binding verification failed")
            changes["database_server"]["new"] = after["database_server"]
            result = _change(False, changes, "Verified catalog binding. Restart and check initialization")
            result.update(target=target, acknowledged=acknowledged)
            return _activation(result)
    except Exception as exc:
        failure = _fail(exc, completed, acknowledged)
        if target:
            failure["target"] = target
        return failure
