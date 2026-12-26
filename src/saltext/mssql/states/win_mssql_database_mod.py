"""Idempotent Salt states for local SQL Server databases."""
from __future__ import annotations
import re
from saltext.mssql.utils._sql import quote_identifier as _quote_identifier

__virtualname__ = "win_mssql_database"

def __virtual__():
    if "win_mssql.database_info" not in __salt__:
        return False, "The win_mssql execution module is not available"
    return __virtualname__

def _base(name):
    return {"name": name, "result": True, "changes": {}, "comment": ""}

def _recovery_model(value):
    if value is None:
        return None
    value = str(value).upper()
    if value not in {"SIMPLE", "FULL", "BULK_LOGGED"}:
        raise ValueError("recovery_model must be SIMPLE, FULL, or BULK_LOGGED")
    return value

def present(name, instance_name="MSSQLSERVER", recovery_model=None,
            compatibility_level=None, collation=None, owner=None):
    """Ensure a database exists and selected mutable properties are configured."""
    ret = _base(name)
    try:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Database name must be a non-empty string")
        recovery_model = _recovery_model(recovery_model)
        if compatibility_level is not None:
            compatibility_level = int(compatibility_level)
            if not 100 <= compatibility_level <= 170:
                raise ValueError("compatibility_level must be between 100 and 170")
        if collation is not None and not re.fullmatch(r"[A-Za-z0-9_]+", str(collation)):
            raise ValueError("collation contains unsupported characters")
        current = __salt__["win_mssql.database_info"](name, instance_name=instance_name, include_files=False)
        if not current.get("result"):
            ret.update(result=False, comment=current.get("error", "Unable to inspect database"))
            return ret
        database_id = _quote_identifier(name)
        if not current.get("exists"):
            changes = {"created": name}
            if __opts__.get("test"):
                ret.update(result=None, changes=changes, comment=f"Database {name!r} would be created")
                return ret
            sql = f"CREATE DATABASE {database_id}" + (f" COLLATE {collation}" if collation else "")
            result = __salt__["win_mssql.execute"](sql, instance_name=instance_name, confirm=True)
            if not result.get("result"):
                ret.update(result=False, comment=result.get("error", "Database creation failed"))
                return ret
            ret["changes"] = changes
            ret["comment"] = f"Created database {name!r}"
            current = __salt__["win_mssql.database_info"](name, instance_name=instance_name, include_files=False)
        db = current.get("database", {})
        statements, changes = [], {}
        if recovery_model and db.get("recovery_model", "").upper() != recovery_model:
            statements.append(f"ALTER DATABASE {database_id} SET RECOVERY {recovery_model}")
            changes["recovery_model"] = {"old": db.get("recovery_model"), "new": recovery_model}
        if compatibility_level is not None and db.get("compatibility_level") != compatibility_level:
            statements.append(f"ALTER DATABASE {database_id} SET COMPATIBILITY_LEVEL = {compatibility_level}")
            changes["compatibility_level"] = {"old": db.get("compatibility_level"), "new": compatibility_level}
        if collation and db.get("collation_name") != collation:
            ret.update(result=False, comment="Collation cannot be changed in-place; use a migration plan.")
            return ret
        if owner and db.get("owner") != owner:
            statements.append(f"ALTER AUTHORIZATION ON DATABASE::{database_id} TO {_quote_identifier(owner)}")
            changes["owner"] = {"old": db.get("owner"), "new": owner}
        if not statements:
            if not ret["changes"]:
                ret["comment"] = f"Database {name!r} is already in the desired state"
            return ret
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment=f"Database {name!r} would be updated")
            return ret
        for statement in statements:
            result = __salt__["win_mssql.execute"](statement, instance_name=instance_name, confirm=True)
            if not result.get("result"):
                ret.update(result=False, comment=result.get("error", "Database update failed"))
                return ret
        ret["changes"].update(changes)
        ret["comment"] = f"Updated database {name!r}"
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret

def absent(name, instance_name="MSSQLSERVER", allow_drop=False):
    """Ensure a database is absent; destructive deletion requires allow_drop=True."""
    ret = _base(name)
    try:
        if name.casefold() in {"master", "model", "msdb", "tempdb"}:
            raise ValueError("System databases cannot be removed by this state")
        current = __salt__["win_mssql.database_info"](name, instance_name=instance_name, include_files=False)
        if not current.get("result"):
            ret.update(result=False, comment=current.get("error", "Unable to inspect database"))
            return ret
        if not current.get("exists"):
            ret["comment"] = f"Database {name!r} is already absent"
            return ret
        if allow_drop is not True:
            ret.update(result=False, comment="Dropping a database is destructive. Set allow_drop=True explicitly.")
            return ret
        changes = {"removed": name}
        if __opts__.get("test"):
            ret.update(result=None, changes=changes, comment=f"Database {name!r} would be dropped")
            return ret
        result = __salt__["win_mssql.execute"](
            f"DROP DATABASE {_quote_identifier(name)}", instance_name=instance_name, confirm=True
        )
        if not result.get("result"):
            ret.update(result=False, comment=result.get("error", "Database drop failed"))
            return ret
        ret.update(changes=changes, comment=f"Dropped database {name!r}")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret

def managed(name, **kwargs):
    """Alias for present; use this when enforcing database properties."""
    return present(name, **kwargs)
