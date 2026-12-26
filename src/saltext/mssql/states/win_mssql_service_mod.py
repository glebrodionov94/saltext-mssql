"""Idempotent state for local SQL Server Windows service status."""
from __future__ import annotations

__virtualname__ = "win_mssql_service"

def __virtual__():
    if "win_mssql_windows.service_status" not in __salt__:
        return False, "The win_mssql_windows execution module is not available"
    return __virtualname__

def running(name="MSSQLSERVER", timeout=60):
    return _set_state(name, "running", timeout)

def stopped(name="MSSQLSERVER", timeout=60, allow_stop=False):
    if allow_stop is not True:
        return {
            "name": name, "result": False, "changes": {},
            "comment": "Stopping SQL Server is disruptive. Set allow_stop=True explicitly.",
        }
    return _set_state(name, "stopped", timeout)

def _set_state(instance_name, desired, timeout):
    ret = {"name": instance_name, "result": True, "changes": {}, "comment": ""}
    try:
        current = __salt__["win_mssql_windows.service_status"](instance_name)
        if not current.get("result"):
            ret.update(result=False, comment=current.get("error", "Unable to inspect SQL Server service"))
            return ret
        old = current.get("state")
        if old == desired:
            ret["comment"] = f"SQL Server service is already {desired}"
            return ret
        changes = {"state": {"old": old, "new": desired}}
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment=f"SQL Server service would be {desired}")
            return ret
        action = "start" if desired == "running" else "stop"
        result = __salt__["win_mssql_windows.service_control"](
            instance_name, action=action, confirm=True, timeout=timeout
        )
        if not result.get("result"):
            ret.update(result=False, comment=result.get("error", "SQL Server service control failed"))
            return ret
        ret.update(changes=changes, comment=f"SQL Server service is now {desired}")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret
