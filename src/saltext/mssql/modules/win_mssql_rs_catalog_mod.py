"""Inspect local report catalog metadata without accessing SQL or executing WMI methods."""

from saltext.mssql.utils import _rs_catalog_provider
from saltext.mssql.utils._platform import is_windows as _is_windows

__virtualname__ = "win_mssql_rs_catalog"

_METHODS = (
    "ListReportServersInDatabase",
    "GenerateDatabaseCreationScript",
    "GenerateDatabaseRightsScript",
    "GenerateDatabaseUpgradeScript",
    "SetDatabaseConnection",
    "InitializeReportServer",
    "SetDatabaseLogonTimeout",
    "SetDatabaseQueryTimeout",
)


def __virtual__():
    if not _is_windows():
        return False, "Report Server requires a Windows Minion"
    return __virtualname__


def info(name="SSRS"):
    """
    Return local catalog settings and advertised methods, not database membership.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_catalog.info name=SSRS
    """
    return _rs_catalog_provider.inspect(name, _METHODS)


_TIMEOUTS = {"logon_timeout": "SetDatabaseLogonTimeout", "query_timeout": "SetDatabaseQueryTimeout"}


def _binding(report, action, database, instance):
    state = report["catalog"]
    fresh = state["database"] is None
    if fresh != (action == "create"):
        return _rs_catalog_provider.failure("Create needs an unbound server; rebind needs an existing catalog")
    target = {"database": database, "instance_name": instance.upper()}
    current = {
        "database": state["database"],
        "instance_name": (state["instance_name"] or "").upper(),
    }
    diff = {
        k: {"old": state[k], "new": v}
        for k, v in target.items()
        if current[k] != v
    }
    methods = ["SetDatabaseConnection"] if diff else []
    if fresh:
        methods.extend(["GenerateDatabaseCreationScript", "GenerateDatabaseRightsScript"])
        checks = ["Confirm both catalog and TempDB names are free and review generated scripts"]
    else:
        checks = [
            "Verify catalog pair ownership, schema and all registered nodes",
            "Require tested database and key backups, separate consent and rollback window",
        ]
    checks.append("Verify standalone local engine, edition, service identity and effective rights")
    return _rs_catalog_provider.review(report, action, methods, checks, diff)


def plan(
    action, name="SSRS", database=None, instance_name=None, logon_timeout=None, query_timeout=None
):
    """
    Return a read-only review, proposed differences and unresolved checks.

    Use create or rebind with both local target names, timeouts with one or
    both positive timeout values in seconds, or rights, initialize or upgrade
    without options. A successful review is not authorization to apply.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_catalog.plan action=timeouts name=SSRS query_timeout=120
    """
    if action not in ("create", "rebind", "rights", "initialize", "upgrade", "timeouts"):
        return _rs_catalog_provider.failure("Select create, rebind, rights, initialize, upgrade or timeouts")
    binding = action in ("create", "rebind")
    if binding and not _rs_catalog_provider.valid_target(database, instance_name):
        return _rs_catalog_provider.failure("Provide simple local database and instance names")
    if not binding and (database is not None or instance_name is not None):
        return _rs_catalog_provider.failure("Only create and rebind accept target names")
    values = {"logon_timeout": logon_timeout, "query_timeout": query_timeout}
    requested = {key: value for key, value in values.items() if value is not None}
    if (action == "timeouts") != bool(requested) or any(
        type(v) is not int or not 1 <= v < 2**31 for v in requested.values()
    ):
        return _rs_catalog_provider.failure("Use positive integer seconds up to 2147483647 only with timeouts")
    report = info(name)
    if not report["result"]:
        return report
    state = report["catalog"]
    if not binding and not state["database"]:
        return _rs_catalog_provider.failure("A local catalog binding is required")
    if state["database"] and state["logon_type"] != 2:
        return _rs_catalog_provider.failure("Only service account bindings can be reviewed")
    if binding:
        return _binding(report, action, database, instance_name)
    if action == "rights":
        return _rs_catalog_provider.review(
            report, action, ["GenerateDatabaseRightsScript"],
            ["Verify service identity, actual grants and least privilege on both databases"],
        )
    if action == "upgrade":
        return _rs_catalog_provider.review(
            report, action, ["GenerateDatabaseUpgradeScript"],
            ["Qualify the vendor upgrade path and rehearse database and key recovery"],
            blockers=["Source schema and target version compatibility are unverified"],
        )
    if action == "initialize":
        needed = not state["initialized"]
        return _rs_catalog_provider.review(
            report, action, ["InitializeReportServer"] if needed else [],
            ["Verify the target public key registration and an already trusted source node"],
            blockers=["Catalog registration and source node access are unknown"] if needed else [],
        )
    diff = {
        key: {"old": state[key], "new": value}
        for key, value in requested.items() if value != state[key]
    }
    return _rs_catalog_provider.review(
        report, action, [_TIMEOUTS[key] for key in diff],
        ["Confirm workload limits and controlled restart requirements"], diff,
    )
