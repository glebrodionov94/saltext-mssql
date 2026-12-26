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


def present(name, database, owner=None, instance_name="MSSQLSERVER"):
    """Ensure a user-defined database role exists."""
    ret = {"name": name, "result": True, "changes": {}, "comment": ""}
    try:
        current = __salt__["win_mssql_security.database_role_list"](database, instance_name)
        if not current.get("result"):
            ret.update(result=False, comment=current.get("error", "Unable to inspect database roles"))
            return ret
        roles = {item.get("name") for item in current.get("roles", [])}
        if name in roles:
            ret["comment"] = f"Database role {name!r} already exists"
            return ret
        changes = {"created": name, "database": database}
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment=f"Database role {name!r} would be created")
            return ret
        result = __salt__["win_mssql_security.create_database_role"](
            name, database, owner=owner, instance_name=instance_name, confirm=True
        )
        if not result.get("result"):
            ret.update(result=False, comment=result.get("error", "Database role creation failed"))
            return ret
        ret.update(changes=changes, comment=f"Created database role {name!r}")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret

def absent(name, database, instance_name="MSSQLSERVER", allow_drop=False):
    """Ensure a database role is absent; deletion requires explicit opt-in."""
    ret = {"name": name, "result": True, "changes": {}, "comment": ""}
    try:
        current = __salt__["win_mssql_security.database_role_list"](database, instance_name)
        if not current.get("result"):
            ret.update(result=False, comment=current.get("error", "Unable to inspect database roles"))
            return ret
        roles = {item.get("name") for item in current.get("roles", [])}
        if name not in roles:
            ret["comment"] = f"Database role {name!r} is already absent"
            return ret
        if allow_drop is not True:
            ret.update(result=False, comment="Dropping a database role requires allow_drop=True")
            return ret
        changes = {"removed": name, "database": database}
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment=f"Database role {name!r} would be dropped")
            return ret
        result = __salt__["win_mssql_security.drop_database_role"](
            name, database, instance_name=instance_name, confirm=True
        )
        if not result.get("result"):
            ret.update(result=False, comment=result.get("error", "Database role removal failed"))
            return ret
        ret.update(changes=changes, comment=f"Dropped database role {name!r}")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret
