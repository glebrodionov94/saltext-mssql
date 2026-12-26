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


def present(name, owner=None, instance_name="MSSQLSERVER"):
    """Ensure a user-defined server role exists."""
    ret = {"name": name, "result": True, "changes": {}, "comment": ""}
    try:
        current = __salt__["win_mssql_security.server_role_list"](instance_name)
        if not current.get("result"):
            ret.update(result=False, comment=current.get("error", "Unable to inspect server roles"))
            return ret
        roles = {item.get("name") for item in current.get("roles", [])}
        if name in roles:
            ret["comment"] = f"Server role {name!r} already exists"
            return ret
        changes = {"created": name}
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment=f"Server role {name!r} would be created")
            return ret
        result = __salt__["win_mssql_security.create_server_role"](
            name, owner=owner, instance_name=instance_name, confirm=True
        )
        if not result.get("result"):
            ret.update(result=False, comment=result.get("error", "Server role creation failed"))
            return ret
        ret.update(changes=changes, comment=f"Created server role {name!r}")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret

def absent(name, instance_name="MSSQLSERVER", allow_drop=False):
    """Ensure a user-defined server role is absent; deletion requires opt-in."""
    ret = {"name": name, "result": True, "changes": {}, "comment": ""}
    try:
        current = __salt__["win_mssql_security.server_role_list"](instance_name)
        if not current.get("result"):
            ret.update(result=False, comment=current.get("error", "Unable to inspect server roles"))
            return ret
        roles = {item.get("name") for item in current.get("roles", [])}
        if name not in roles:
            ret["comment"] = f"Server role {name!r} is already absent"
            return ret
        role_data = next(item for item in current.get("roles", []) if item.get("name") == name)
        if role_data.get("is_fixed_role"):
            ret.update(result=False, comment="Fixed server roles cannot be removed")
            return ret
        if allow_drop is not True:
            ret.update(result=False, comment="Dropping a server role requires allow_drop=True")
            return ret
        changes = {"removed": name}
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment=f"Server role {name!r} would be dropped")
            return ret
        result = __salt__["win_mssql_security.drop_server_role"](
            name, instance_name=instance_name, confirm=True
        )
        if not result.get("result"):
            ret.update(result=False, comment=result.get("error", "Server role removal failed"))
            return ret
        ret.update(changes=changes, comment=f"Dropped server role {name!r}")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret
