"""Idempotent state for local SQL Server Windows service status."""
from __future__ import annotations

from saltext.mssql.utils._connection import _local_server

__virtualname__ = "win_mssql_service"

def __virtual__():
    if "win_mssql_windows.service_status" not in __salt__:
        return False, "The win_mssql_windows execution module is not available"
    return __virtualname__


def running(name="MSSQLSERVER", timeout=60, instance_name=None):
    """Start the explicit instance_name. Name is a label, timeout is seconds (minimum 5).

    Preview never starts a service. An already running service returns no changes.

    .. code-block:: yaml

        engine_ready:
          win_mssql_service.running:
            - instance_name: REPORTS
    """
    return _set_state(name, instance_name, "running", timeout)


def stopped(name="MSSQLSERVER", timeout=60, allow_stop=False, instance_name=None):
    """Stop the explicit instance_name only with explicit consent, even for preview.

    Name is a label, timeout is seconds (minimum 5). Preview never stops a
    service. An already stopped service returns no changes.

    .. code-block:: yaml

        maintenance_window:
          win_mssql_service.stopped:
            - instance_name: REPORTS
            - allow_stop: true
    """
    if allow_stop is not True:
        return {
            "name": name, "result": False, "changes": {},
            "comment": "Stopping SQL Server is disruptive. Set allow_stop=True explicitly.",
        }
    return _set_state(name, instance_name, "stopped", timeout)


def _set_state(name, instance_name, desired, timeout):
    ret = {"name": name, "result": False, "changes": {}, "comment": ""}
    try:
        test = __opts__.get("test", False)
        if type(test) is not bool or type(timeout) is not int or timeout < 5:
            ret["comment"] = "Require boolean test and integer timeout of at least 5 seconds"
            return ret
        try:
            _local_server(instance_name)
        except ValueError:
            ret["comment"] = "Specify instance_name explicitly, including MSSQLSERVER for the default engine"
            return ret
        current = __salt__["win_mssql_windows.service_status"](instance_name)
        old = current.get("state")
        if current.get("result") is not True or old not in ("running", "stopped"):
            ret["comment"] = "Cannot verify a stable SQL Server service state"
            return ret
        if old == desired:
            ret.update(result=True, comment=f"SQL Server service is already {desired}")
            return ret
        changes = {"state": {"old": old, "new": desired}}
        if test:
            ret.update(result=None, changes=changes, comment=f"SQL Server service would be {desired}")
            return ret
        action = "start" if desired == "running" else "stop"
        result = __salt__["win_mssql_windows.service_control"](
            instance_name, action=action, confirm=True, timeout=timeout
        )
        if result.get("result") is not True or result.get("output") not in ([], [action]):
            ret["comment"] = "SQL Server service control failed; inspect before retrying"
        elif result["output"]:
            ret.update(result=True, changes=changes, comment=f"SQL Server service is now {desired}")
        else:
            ret.update(result=True, comment=f"SQL Server service is already {desired}")
    except Exception:
        ret.update(result=False, comment="Cannot reconcile SQL Server service; inspect before retrying")
    return ret
