"""Review local report catalog metadata and reconcile catalog timeouts."""

from saltext.mssql.utils import _operation
from saltext.mssql.utils import _reporting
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
    Read item.state and item.metadata.advertised_methods. Pass nonempty
    item.settings to manage_timeouts with the same name.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_catalog.info name=SSRS
    """
    report = _rs_catalog_provider.inspect(name, _METHODS, requested={})
    if report["result"]:
        state = report["catalog"]
        settings = {} if report.pop("blockers") else {
            key: state[key] for key in _rs_catalog_provider.TIMEOUTS if state[key] > 0
        }
        return _reporting.item(state["name"], state, settings,
                               metadata={"advertised_methods": report["advertised_methods"]})
    return report


def _timeouts(settings):
    if not isinstance(settings, dict) or not settings or settings.keys() - _rs_catalog_provider.TIMEOUTS.keys():
        return None
    if any(type(v) is not int or not 1 <= v < 2**31 for v in settings.values()):
        return None
    return {k: settings[k] for k in _rs_catalog_provider.TIMEOUTS if k in settings}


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
    action, name="SSRS", database=None, instance_name=None, settings=None
):
    """
    Return a read-only review, proposed differences and unresolved checks.

    Use create or rebind with both local target names, timeouts with one or
    both positive timeout values in seconds, or rights, initialize or upgrade
    without options. Upgrade shows candidate script inputs only and stays
    blocked. A successful review is not authorization to apply.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_catalog.plan action=timeouts name=SSRS 'settings={"query_timeout":120}'
    """
    if action not in ("create", "rebind", "rights", "initialize", "upgrade", "timeouts"):
        return _rs_catalog_provider.failure("Select create, rebind, rights, initialize, upgrade or timeouts")
    binding = action in ("create", "rebind")
    if binding and not _rs_catalog_provider.valid_target(database, instance_name):
        return _rs_catalog_provider.failure("Provide simple local database and instance names")
    if not binding and (database is not None or instance_name is not None):
        return _rs_catalog_provider.failure("Only create and rebind accept target names")
    requested = _timeouts(settings)
    if (action == "timeouts" and not requested) or (action != "timeouts" and settings is not None):
        return _rs_catalog_provider.failure("Use positive integer seconds up to 2147483647 only with timeouts")
    report = _rs_catalog_provider.inspect(name, _METHODS, upgrade=action == "upgrade", requested=requested or None)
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
        blockers = ["Source schema and target version compatibility are unverified"]
        if not report["script_inputs"]:
            blockers.append("Missing or malformed Report Server Version")
        return _rs_catalog_provider.review(
            report, action, ["GenerateDatabaseUpgradeScript"],
            ["Qualify the vendor upgrade path and rehearse database and key recovery"],
            blockers=blockers,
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
        report, action, [_rs_catalog_provider.TIMEOUTS[key] for key in diff],
        ["Confirm workload limits and controlled restart requirements"], diff, blockers=report["blockers"],
    )


def manage_timeouts(name="SSRS", settings=None, confirm=False, test=False):
    """
    Reconcile local catalog timeout seconds. Return result, changes and comment or error.

    Preview returns drift under plan, not changes. Writes require confirm=True and an initialized
    local service account binding. A failed operation may have partial changes.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_rs_catalog.manage_timeouts name=SSRS 'settings={"query_timeout":60}' test=True
    """
    if type(confirm) is not bool or type(test) is not bool:
        return _operation.outcome("failed", "Use Boolean confirm and test", code="invalid_flags", stage="validation")
    requested = _timeouts(settings)
    if not requested:
        return _operation.outcome("failed", "Provide positive integer seconds up to 2147483647",
                                  code="invalid_settings", stage="validation")
    return _rs_catalog_provider.reconcile(name, requested, confirm, test)
