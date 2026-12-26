"""Idempotent states for local SQL Server database users."""
from __future__ import annotations
__virtualname__ = "win_mssql_database_user"

def __virtual__():
    if "win_mssql_security.database_user_info" not in __salt__:
        return False, "The win_mssql_security execution module is not available"
    return __virtualname__

def present(name, database, login_name=None, default_schema=None, instance_name="MSSQLSERVER"):
    ret = {"name": name, "result": True, "changes": {}, "comment": ""}
    try:
        current = __salt__["win_mssql_security.database_user_info"](name, database, instance_name)
        if not current.get("result"):
            ret.update(result=False, comment=current.get("error", "Unable to inspect database user"))
            return ret
        if not current.get("exists"):
            changes = {"created": name, "database": database, "login": login_name}
            if __opts__.get("test"):
                ret.update(result=None, changes=changes, comment=f"Database user {name!r} would be created")
                return ret
            result = __salt__["win_mssql_security.create_database_user"](
                name, database, login_name=login_name, default_schema=default_schema,
                instance_name=instance_name, confirm=True,
            )
            if not result.get("result"):
                ret.update(result=False, comment=result.get("error", "Database user creation failed"))
                return ret
            ret.update(changes=changes, comment=f"Created database user {name!r}")
            return ret
        user = current.get("user") or {}
        if login_name and user.get("login_name") != login_name:
            changes = {"login": {"old": user.get("login_name"), "new": login_name}}
            if __opts__.get("test"):
                ret.update(result=None, changes=changes, comment=f"Database user {name!r} would be remapped")
                return ret
            result = __salt__["win_mssql_security.map_database_user"](
                name, login_name, database, instance_name=instance_name, confirm=True,
            )
            if not result.get("result"):
                ret.update(result=False, comment=result.get("error", "Database user remapping failed"))
                return ret
            ret.update(changes=changes, comment=f"Remapped database user {name!r}")
            return ret
        ret["comment"] = f"Database user {name!r} is already in the desired state"
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret

def absent(name, database, instance_name="MSSQLSERVER", allow_drop=False):
    ret = {"name": name, "result": True, "changes": {}, "comment": ""}
    try:
        current = __salt__["win_mssql_security.database_user_info"](name, database, instance_name)
        if not current.get("result"):
            ret.update(result=False, comment=current.get("error", "Unable to inspect database user"))
            return ret
        if not current.get("exists"):
            ret["comment"] = f"Database user {name!r} is already absent"
            return ret
        if allow_drop is not True:
            ret.update(result=False, comment="Dropping a database user is destructive. Set allow_drop=True explicitly.")
            return ret
        changes = {"removed": name, "database": database}
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment=f"Database user {name!r} would be dropped")
            return ret
        result = __salt__["win_mssql_security.drop_database_user"](
            name, database, instance_name=instance_name, confirm=True,
        )
        if not result.get("result"):
            ret.update(result=False, comment=result.get("error", "Database user removal failed"))
            return ret
        ret.update(changes=changes, comment=f"Dropped database user {name!r}")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret
