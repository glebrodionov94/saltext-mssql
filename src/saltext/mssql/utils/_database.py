"""Shared, loader-independent database lifecycle planning and verification."""

import re

from saltext.mssql.utils._connection import _local_server
from saltext.mssql.utils._sql import quote_identifier

_SYSTEM_IDS = {1, 2, 3, 4, 32767}
_SYSTEM = {"master", "model", "tempdb", "msdb", "mssqlsystemresource"}


class _Refusal(ValueError):
    """Only fixed lifecycle diagnostics may cross the Salt boundary."""


def _identifier(value):
    if (not isinstance(value, str) or not value or value.strip() != value
            or any(ord(c) < 32 for c in value) or len(value.encode("utf-16le")) > 256):
        raise _Refusal("Invalid database or owner identifier")
    return quote_identifier(value)


def _level(salt, value, instance):
    if not re.fullmatch(r"1[0-7]0", str(value)):
        raise _Refusal("compatibility_level must be a discrete level from 100 to 170")
    info = salt["win_mssql.server_info"](instance_name=instance)
    if info.get("result") is not True:
        raise _Refusal("Cannot detect SQL Server version")
    major = int(info["server"]["product_version"].split(".")[0])
    if major not in range(10, 18) or int(value) > major * 10:
        raise _Refusal("Unsupported compatibility_level for SQL Server version")
    return int(value)


def _read(salt, name, instance):
    info = salt["win_mssql.database_info"](name, instance_name=instance, include_files=False)
    if info.get("result") is not True:
        raise _Refusal("Unable to inspect database")
    db = info.get("database")
    if info.get("exists") is False and not db:
        return None
    if info.get("exists") is not True or not isinstance(db, dict) or db.get("name") != name:
        raise _Refusal("Cannot resolve exact database name")
    number, created = db.get("database_id"), db.get("create_date")
    if (type(number) is not int or number <= 0 or not isinstance(created, str)
            or not created.strip()):
        raise _Refusal("Incomplete database identity")
    return db.copy()


def _same(before, after):
    if after is None or any(before[k] != after[k] for k in ("database_id", "create_date")):
        raise _Refusal("Database identity changed; inspect before retrying")


def _plan(name, db, desired):
    changes = {"created": name} if db is None else {}
    for key, value in desired.items():
        column = "collation_name" if key == "collation" else key
        old = None if db is None else db[column]
        if db is not None and (not isinstance(old, type(value)) or isinstance(old, bool) or not old):
            raise _Refusal(f"Incomplete inventory for {key}")
        if old != value:
            if key == "collation" and db is not None:
                raise _Refusal("Collation cannot be changed in-place; use a migration plan.")
            changes[key] = {"old": old, "new": value}
    return changes


def _execute(salt, statement, instance):
    result = salt["win_mssql.execute"](statement, instance_name=instance, confirm=True)
    if result.get("result") is not True:
        raise _Refusal("Database modification failed; inspect before retrying")


def reconcile(salt, name, *, mode, instance_name="MSSQLSERVER", recovery_model=None,
              compatibility_level=None, collation=None, owner=None, allow_drop=False, test=False):
    """Plan or apply one lifecycle request, reporting verified progress only on apply."""
    ret = {"name": name, "result": True, "changes": {}, "comment": ""}
    try:
        if type(test) is not bool or type(allow_drop) is not bool:
            raise _Refusal("test and allow_drop must be literal booleans")
        if mode not in ("present", "create", "alter", "drop"):
            raise _Refusal("Invalid database lifecycle mode")
        if mode == "drop" and any(v is not None for v in (
                recovery_model, compatibility_level, collation, owner)):
            raise _Refusal("Drop does not accept database properties")
        _local_server(instance_name)
        identifier = _identifier(name)
        desired, statements = {}, {}
        if collation is not None:
            if not isinstance(collation, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,128}", collation):
                raise _Refusal("Invalid collation")
            desired["collation"] = collation
        if recovery_model is not None:
            model = str(recovery_model).upper()
            if model not in {"SIMPLE", "FULL", "BULK_LOGGED"}:
                raise _Refusal("recovery_model must be SIMPLE, FULL, or BULK_LOGGED")
            desired["recovery_model"] = model
            statements["recovery_model"] = f"ALTER DATABASE {identifier} SET RECOVERY {model}"
        if compatibility_level is not None:
            level = _level(salt, compatibility_level, instance_name)
            desired["compatibility_level"] = level
            statements["compatibility_level"] = f"ALTER DATABASE {identifier} SET COMPATIBILITY_LEVEL = {level}"
        if owner is not None:
            principal = _identifier(owner)
            desired["owner"] = owner
            statements["owner"] = f"ALTER AUTHORIZATION ON DATABASE::{identifier} TO {principal}"

        db = _read(salt, name, instance_name)
        if mode == "alter" and db is None:
            raise _Refusal("Cannot alter a missing database")
        if mode == "drop":
            if db is None and name.casefold() not in _SYSTEM:
                ret["comment"] = "Database is already absent"
                return ret
            if not allow_drop:
                raise _Refusal("Dropping a database is destructive. Set allow_drop=True explicitly.")
            plan = {"removed": name}
            action = "dropped"
        else:
            plan = _plan(name, db, desired)
            if not plan:
                ret["comment"] = "Database is already in the desired state"
                return ret
            if mode == "create" and db is not None:
                raise _Refusal("Existing database differs; create cannot alter it")
            action = "created" if db is None else "updated"
        if name.casefold() in _SYSTEM or (db and db["database_id"] in _SYSTEM_IDS):
            raise _Refusal("System databases are protected")
        if test:
            ret.update(result=None, changes=plan, comment=f"Database would be {action}")
            return ret

        # Recheck at the write boundary. Separate provider calls are not atomic.
        current = _read(salt, name, instance_name)
        if db is not None:
            _same(db, current)
        elif current is not None:
            raise _Refusal("Database appeared before creation; inspect before retrying")
        if mode == "drop":
            _execute(salt, f"DROP DATABASE {identifier}", instance_name)
            if _read(salt, name, instance_name) is not None:
                raise _Refusal("Cannot verify database removal")
            ret.update(changes=plan, comment="Dropped database")
            return ret
        if current is None:
            suffix = f" COLLATE {collation}" if collation else ""
            _execute(salt, f"CREATE DATABASE {identifier}{suffix}", instance_name)
            current = _read(salt, name, instance_name)
            if current is None or current["database_id"] in _SYSTEM_IDS:
                raise _Refusal("Cannot verify database creation")
            ret["changes"]["created"] = name
            if collation and current.get("collation_name") == collation:
                ret["changes"]["collation"] = plan["collation"]

        # Model defaults or an earlier ALTER can satisfy subsequent properties.
        for key, statement in statements.items():
            change = _plan(name, current, desired).get(key)
            if not change:
                continue
            _execute(salt, statement, instance_name)
            after = _read(salt, name, instance_name)
            _same(current, after)
            if after.get(key) != change["new"]:
                raise _Refusal(f"Cannot verify {key}")
            ret["changes"][key] = change
            current = after
        if _plan(name, current, desired):
            raise _Refusal("Database properties still differ")
        ret["comment"] = "Verified database"
    except _Refusal as exc:
        ret.update(result=False, comment=str(exc))
    except Exception:
        ret.update(result=False, comment="Database operation failed; inspect before retrying")
    return ret
