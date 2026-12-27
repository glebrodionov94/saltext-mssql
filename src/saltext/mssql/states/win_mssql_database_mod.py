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

def _level(value, instance):
    if not re.fullmatch(r"1[0-7]0", str(value)):
        raise ValueError("compatibility_level must be a discrete level from 100 to 170")
    info = __salt__["win_mssql.server_info"](instance_name=instance)
    if not info.get("result"):
        raise ValueError(info.get("error") or "Cannot detect SQL Server version")
    version = info["server"]["product_version"]
    major = int(version.split(".")[0])
    if major not in range(10, 18) or int(value) > major * 10:
        raise ValueError(f"Unsupported compatibility_level {value} for SQL Server {version}")
    return int(value)


def _read(name, instance):
    info = __salt__["win_mssql.database_info"](name, instance_name=instance, include_files=False)
    if not info.get("result"):
        raise ValueError(info.get("error") or "Unable to inspect database")
    if info.get("exists") is False:
        return None
    if info.get("exists") is not True or not info.get("database"):
        raise ValueError("Incomplete database inventory")
    return info["database"]


def _plan(name, db, desired):
    changes = {"created": name} if db is None else {}
    for key, value in desired.items():
        column = "collation_name" if key == "collation" else key
        old = None if db is None else db[column]
        if old != value:
            if key == "collation" and db is not None:
                raise ValueError("Collation cannot be changed in-place; use a migration plan.")
            changes[key] = {"old": old, "new": value}
    return changes


def _execute(statement, instance):
    result = __salt__["win_mssql.execute"](statement, instance_name=instance, confirm=True)
    if not result.get("result"):
        raise ValueError(result.get("error") or "Database modification failed")


def present(name, instance_name="MSSQLSERVER", recovery_model=None,
            compatibility_level=None, collation=None, owner=None):
    """Preview requested properties, then apply and verify only differences.

    Return empty changes on convergence. A failed operation may leave a
    partially configured database; never drop it as automatic rollback.

    .. code-block:: yaml

        Lab:
          win_mssql_database.present:
            - compatibility_level: 150
            - recovery_model: SIMPLE
    """
    ret = _base(name)
    try:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("name must be a non-empty database name")
        identifier = _quote_identifier(name)
        desired, statements = {}, {}
        if collation is not None:
            if not isinstance(collation, str) or not re.fullmatch(r"[A-Za-z0-9_]+", collation):
                raise ValueError("collation contains unsupported characters")
            desired["collation"] = collation
        if recovery_model is not None:
            model = _recovery_model(recovery_model)
            desired["recovery_model"] = model
            statements["recovery_model"] = f"ALTER DATABASE {identifier} SET RECOVERY {model}"
        if compatibility_level is not None:
            level = _level(compatibility_level, instance_name)
            desired["compatibility_level"] = level
            statements["compatibility_level"] = f"ALTER DATABASE {identifier} SET COMPATIBILITY_LEVEL = {level}"
        if owner is not None:
            principal = _quote_identifier(owner)
            desired["owner"] = owner
            statements["owner"] = f"ALTER AUTHORIZATION ON DATABASE::{identifier} TO {principal}"

        db = _read(name, instance_name)
        plan = _plan(name, db, desired)
        if not plan:
            ret["comment"] = f"Database {name!r} is already in the desired state"
            return ret
        if __opts__.get("test"):
            action = "created" if db is None else "updated"
            ret.update(result=None, changes=plan, comment=f"Database {name!r} would be {action}")
            return ret

        if db is None:
            suffix = f" COLLATE {collation}" if collation else ""
            _execute(f"CREATE DATABASE {identifier}{suffix}", instance_name)
            ret["changes"]["created"] = name
            db = _read(name, instance_name)
            if db is None:
                raise ValueError("Cannot verify database creation")
            if collation and db.get("collation_name") == collation:
                ret["changes"]["collation"] = plan["collation"]
            # Defaults inherited from model may already satisfy requested fields.
            plan = _plan(name, db, desired)
        for key, change in plan.items():
            _execute(statements[key], instance_name)
            db = _read(name, instance_name)
            if db is None or db.get(key) != change["new"]:
                raise ValueError(f"Cannot verify {key}; expected {change['new']!r}")
            ret["changes"][key] = change
        remaining = _plan(name, db, desired)
        if remaining:
            raise ValueError(f"Database properties still differ: {remaining}")
        ret["comment"] = f"Verified database {name!r}"
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
    return ret


def absent(name, instance_name="MSSQLSERVER", allow_drop=False):
    """Return empty changes if absent; preview or verify a single drop otherwise.

    System databases are protected. Removal requires explicit allow_drop=True.
    A failed readback leaves the outcome unverified; inspect before retrying.

    .. code-block:: yaml

        RetiredLab:
          win_mssql_database.absent:
            - allow_drop: false
    """
    ret = _base(name)
    try:
        if name.casefold() in {"master", "model", "msdb", "tempdb"}:
            raise ValueError("System databases cannot be removed by this state")
        if _read(name, instance_name) is None:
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
        if _read(name, instance_name) is not None:
            raise ValueError(f"Cannot verify removal of database {name!r}; still present")
        ret.update(changes=changes, comment=f"Dropped database {name!r}")
        return ret
    except Exception as exc:
        ret.update(result=False, comment=str(exc))
        return ret

def managed(name, **kwargs):
    """Alias for present; use this when enforcing database properties."""
    return present(name, **kwargs)
