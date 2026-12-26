"""Idempotent states for SQL Server server-role membership."""
from __future__ import annotations
__virtualname__ = "win_mssql_role"

def __virtual__():
    if "win_mssql_security.server_role_membership" not in __salt__:
        return False, "The win_mssql_security execution module is not available"
    return __virtualname__

def member_present(name, member, instance_name="MSSQLSERVER"):
    return _membership(name, member, instance_name, True)

def member_absent(name, member, instance_name="MSSQLSERVER"):
    return _membership(name, member, instance_name, False)

def _membership(role, member, instance_name, desired):
    ret = {"name": role, "result": True, "changes": {}, "comment": ""}
    try:
        current = __salt__["win_mssql_security.server_role_membership"](role, member, instance_name)
        if not current.get("result"):
            ret.update(result=False, comment=current.get("error", "Unable to inspect server-role membership"))
            return ret
        present = bool(current.get("is_member"))
        if present == desired:
            ret["comment"] = "Server-role membership is already in the desired state"
            return ret
        changes = {"member": {"name": member, "present": desired}}
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment="Server-role membership would be updated")
            return ret
        result = __salt__["win_mssql_security.set_server_role_member"](
            role, member, add=desired, instance_name=instance_name, confirm=True,
        )
        if not result.get("result"):
            ret.update(result=False, comment=result.get("error", "Server-role membership update failed"))
            return ret
        ret.update(changes=changes, comment="Updated server-role membership")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret
