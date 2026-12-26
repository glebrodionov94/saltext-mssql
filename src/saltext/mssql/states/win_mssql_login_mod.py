"""Idempotent states for SQL Server logins."""
from __future__ import annotations
__virtualname__ = "win_mssql_login"

def __virtual__():
    if "win_mssql_security.login_info" not in __salt__:
        return False, "The win_mssql_security execution module is not available"
    return __virtualname__

def present(name, login_type="windows", password_profile=None, instance_name="MSSQLSERVER",
            default_database="master", check_policy=True, check_expiration=False):
    ret = {"name": name, "result": True, "changes": {}, "comment": ""}
    try:
        current = __salt__["win_mssql_security.login_info"](name, instance_name)
        if not current.get("result"):
            ret.update(result=False, comment=current.get("error", "Unable to inspect login"))
            return ret
        if current.get("exists"):
            ret["comment"] = f"Login {name!r} already exists"
            return ret
        changes = {"created": name}
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment=f"Login {name!r} would be created")
            return ret
        result = __salt__["win_mssql_security.create_login"](
            name, login_type=login_type, password_profile=password_profile,
            instance_name=instance_name, default_database=default_database,
            check_policy=check_policy, check_expiration=check_expiration, confirm=True,
        )
        if not result.get("result"):
            ret.update(result=False, comment=result.get("error", "Login creation failed"))
            return ret
        ret.update(changes=changes, comment=f"Created login {name!r}")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret

def absent(name, instance_name="MSSQLSERVER", allow_drop=False):
    ret = {"name": name, "result": True, "changes": {}, "comment": ""}
    try:
        current = __salt__["win_mssql_security.login_info"](name, instance_name)
        if not current.get("result"):
            ret.update(result=False, comment=current.get("error", "Unable to inspect login"))
            return ret
        if not current.get("exists"):
            ret["comment"] = f"Login {name!r} is already absent"
            return ret
        if allow_drop is not True:
            ret.update(result=False, comment="Dropping a login is destructive. Set allow_drop=True explicitly.")
            return ret
        changes = {"removed": name}
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment=f"Login {name!r} would be dropped")
            return ret
        result = __salt__["win_mssql_security.drop_login"](name, instance_name, confirm=True)
        if not result.get("result"):
            ret.update(result=False, comment=result.get("error", "Login removal failed"))
            return ret
        ret.update(changes=changes, comment=f"Dropped login {name!r}")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret

def enabled(name, instance_name="MSSQLSERVER"):
    return _set_enabled(name, True, instance_name)

def disabled(name, instance_name="MSSQLSERVER"):
    return _set_enabled(name, False, instance_name)

def _set_enabled(name, enabled, instance_name):
    ret = {"name": name, "result": True, "changes": {}, "comment": ""}
    try:
        current = __salt__["win_mssql_security.login_info"](name, instance_name)
        if not current.get("result") or not current.get("exists"):
            ret.update(result=False, comment=current.get("error", f"Login {name!r} does not exist"))
            return ret
        old = bool(current["login"].get("is_disabled"))
        desired_disabled = not enabled
        if old == desired_disabled:
            ret["comment"] = f"Login {name!r} is already {'disabled' if desired_disabled else 'enabled'}"
            return ret
        changes = {"enabled": {"old": not old, "new": enabled}}
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment=f"Login {name!r} would be updated")
            return ret
        result = __salt__["win_mssql_security.set_login_enabled"](
            name, enabled=enabled, instance_name=instance_name, confirm=True
        )
        if not result.get("result"):
            ret.update(result=False, comment=result.get("error", "Login state change failed"))
            return ret
        ret.update(changes=changes, comment=f"Updated login {name!r}")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret
