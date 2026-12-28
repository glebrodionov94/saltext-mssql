"""Local SQL Server Audit inventory and guarded reconciliation."""

from contextlib import closing

from saltext.mssql.utils import _operation
from saltext.mssql.utils import _audit
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_audit"


def __virtual__():
    if not is_windows():
        return False, "SQL Audit requires Windows"
    return __virtualname__


def inventory(instance_name="MSSQLSERVER"):
    """
    Return local audits and specifications keyed by scope, database and name.
    Requires sysadmin and readable databases; incomplete reads fail closed.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_audit.inventory instance_name=MSSQLSERVER
    """
    try:
        with closing(connect(instance_name, __pillar__, 15, "master")) as conn:
            data = dict(_audit.snapshot(conn))
            items = [_audit.inventory_item(row, instance_name) for row in data.pop("items")]
            return dict(result=True, items=items, metadata=dict(instance_name=instance_name, **data))
    except _audit.Refusal as exc:
        return dict(result=False, error=str(exc))
    except Exception:
        return dict(result=False, error="Audit inventory unavailable")


def manage(name, scope="audit", instance_name="MSSQLSERVER", database=None, settings={},
           ensure="managed", allow_drop=False, allow_change=False,
           test=False, confirm=False, add_groups=None, remove_groups=None,
           allow_remove=False):
    """
    Plan or apply one FILE audit or group specification and return verified changes.
    Progress separates attempted, completed and verified operations.
    Set test=True for preview. confirm=True executes immediately. Removal requires
    allow_drop; disruptive configuration changes require allow_change.
    Instead of actions, use add_groups or remove_groups on an existing disabled
    specification with enabled=False and its exact FILE audit target. Removal
    of groups requires allow_remove=True. Unlisted groups are preserved.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_audit.manage name=Trail settings='{"target":"C:/Logs"}' test=True
        salt-call --local win_mssql_audit.manage name=LoginEvents scope=server settings='{"target":"Trail","enabled":false}' add_groups='[LOGOUT_GROUP]' test=True
    """
    outcome = None
    try:
        if remove_groups is not None and allow_remove is not True:
            raise _audit.Refusal("Removing groups requires allow_remove=True")
        if (not isinstance(settings, dict) or settings.keys() - {"target", "actions", "enabled"}
                or any(value is None for value in settings.values())
                or (ensure == "absent" and settings)
                or type(settings.get("enabled", True)) is not bool):
            raise _audit.Refusal("Invalid audit settings")
        target, actions, enabled = (settings.get(key) for key in ("target", "actions", "enabled"))
        flags = (test, confirm, allow_drop, allow_remove, allow_change)
        if any(type(flag) is not bool for flag in flags) or not (test or confirm):
            raise _audit.Refusal("Use test=True or confirm=True")
        _audit.validate_present(scope, target, actions)
        if (add_groups is not None or remove_groups is not None) and enabled is not False:
            raise _audit.Refusal("Incremental edits require enabled=False")
        with closing(connect(instance_name, __pillar__, 15, "master")) as conn:
            outcome = _audit.reconcile(conn, name, scope, database, target, actions, enabled,
                                       ensure, allow_drop, allow_change, test,
                                       add_groups, remove_groups, allow_remove)
        if "progress" in outcome:
            outcome["progress"]["identity"]["instance_name"] = instance_name
        return outcome
    except _audit.Refusal as exc:
        return _operation.outcome("failed", str(exc), code="preflight_failed", stage="preflight")
    except Exception:
        if outcome:
            return _audit.close_failure(outcome)
        return _operation.outcome("failed", "Audit inventory or validation failed",
                                  code="read_failed", stage="preflight")
