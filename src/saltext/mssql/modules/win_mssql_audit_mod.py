"""Local SQL Server Audit inventory and guarded reconciliation."""

from contextlib import closing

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
            return dict(result=True, instance_name=instance_name, **_audit.snapshot(conn))
    except _audit.Refusal as exc:
        return dict(result=False, error=str(exc))
    except Exception:
        return dict(result=False, error="Audit inventory unavailable")


def manage(name, scope="audit", instance_name="MSSQLSERVER", database=None, target=None,
           actions=None, enabled=True, ensure="managed", allow_drop=False, allow_change=False,
           test=False, confirm=False):
    """
    Plan or apply one FILE audit or group specification and return verified changes.
    Set test=True for preview. confirm=True executes immediately. Removal requires
    allow_drop; disruptive configuration changes require allow_change.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_audit.manage name=Trail target=C:/Logs test=True
    """
    try:
        if type(test) is not bool or not (test or confirm is True):
            raise _audit.Refusal("Use test=True or confirm=True")
        with closing(connect(instance_name, __pillar__, 15, "master")) as conn:
            return _audit.reconcile(conn, name, scope, database, target, actions, enabled,
                                    ensure, allow_drop, allow_change, test)
    except _audit.Refusal as exc:
        return dict(result=False, error=str(exc))
    except Exception:
        return dict(result=False, error="Audit inventory or validation failed")
