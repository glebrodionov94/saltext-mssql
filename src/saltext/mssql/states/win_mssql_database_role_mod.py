"""Idempotent states for database role membership."""
from __future__ import annotations
__virtualname__ = "win_mssql_database_role"

def __virtual__():
    if "win_mssql_security.database_role_membership" not in __salt__:
        return False, "The win_mssql_security execution module is not available"
    return __virtualname__

def member_present(name, member, database, instance_name="MSSQLSERVER"):
    return _membership(name, member, database, instance_name, True)

def member_absent(name, member, database, instance_name="MSSQLSERVER"):
    return _membership(name, member, database, instance_name, False)

def _membership(role, member, database, instance_name, desired):
    ret = {"name": role, "result": True, "changes": {}, "comment": ""}
    try:
        current = __salt__["win_mssql_security.database_role_membership"](
            role, member, database, instance_name
        )
        if not current.get("result"):
            ret.update(result=False, comment=current.get("error", "Unable to inspect role membership"))
            return ret
        present = bool(current.get("is_member"))
        if present == desired:
            ret["comment"] = "Database role membership is already in the desired state"
            return ret
        changes = {"member": {"name": member, "present": desired}}
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment="Database role membership would be updated")
            return ret
        result = __salt__["win_mssql_security.set_database_role_member"](
            role, member, database, add=desired, instance_name=instance_name, confirm=True
        )
        if not result.get("result"):
            ret.update(result=False, comment=result.get("error", "Role membership update failed"))
            return ret
        ret.update(changes=changes, comment="Updated database role membership")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret
