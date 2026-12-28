"""Shared, loader-independent database lifecycle planning and verification."""

import re
from uuid import UUID

from saltext.mssql.utils import _operation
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


def progress(test, phase="preflight", uncertain=False):
    """Execution metadata; never put diagnostics into a State changes map."""
    mode = "preview" if test is True else "apply" if test is False else "invalid"
    return {"mode": mode, "phase": phase, "uncertain": uncertain}


def valid_default_group(group, kind, online):
    """Both storage and database options require the same writable physical target."""
    return (group["type"] == kind and type(group.get("data_space_id")) is int
            and group["data_space_id"] > 0 and group["is_read_only"] == 0 and online == 1)


def valid_level(value):
    return type(value) is int and value in range(100, 171, 10)


def settings(row):
    """Lifecycle kwargs only; collation is a create-only assertion on repeat."""
    result = {}
    if row["recovery_model"] in ("SIMPLE", "FULL", "BULK_LOGGED"):
        result["recovery_model"] = row["recovery_model"]
    if valid_level(row["compatibility_level"]):
        result["compatibility_level"] = row["compatibility_level"]
    if re.fullmatch(r"[A-Za-z0-9_]{1,128}", row["collation_name"] or ""):
        result["collation"] = row["collation_name"]
    try:
        _identifier(row["owner"])
    except _Refusal:
        pass
    else:
        result["owner"] = row["owner"]
    return result


def _level(salt, value, instance):
    if not valid_level(value):
        raise _Refusal("compatibility_level must be a discrete level from 100 to 170")
    info = salt["win_mssql.server_info"](instance_name=instance)
    if info.get("result") is not True or "error" in info:
        raise _Refusal("Cannot detect SQL Server version")
    major = int(info["server"]["product_version"].split(".")[0])
    if major not in range(10, 18) or int(value) > major * 10:
        raise _Refusal("Unsupported compatibility_level for SQL Server version")
    return int(value)


def same_scope(reply, instance, name=None):
    """Reject contradictory catalog selectors even on negative lookups."""
    return (reply.get("instance_name", instance) == instance
            and (name is None or reply.get("name", name) == name))


def _read(salt, name, instance):
    info = salt["win_mssql.database_info"](name, instance_name=instance, include_files=False)
    if info.get("result") is not True or "error" in info:
        raise _Refusal("Unable to inspect database")
    if not same_scope(info, instance, name):
        raise _Refusal("Database lookup scope mismatch")
    db = info.get("database")
    if info.get("exists") is False and (db is None or db == {}):
        return None
    if info.get("exists") is not True or not isinstance(db, dict) or db.get("name") != name:
        raise _Refusal("Cannot resolve exact database name")
    number, created = db.get("database_id"), db.get("create_date")
    if (type(number) is not int or number <= 0 or not isinstance(created, str)
            or not created.strip()):
        raise _Refusal("Incomplete database identity")
    return db.copy()


def _same(before, after):
    if after is None or any(before[k] != after[k] for k in ("database_id", "create_date", "database_guid")):
        raise _Refusal("Database identity changed; inspect before retrying")


def _plan(name, db, desired):
    changes = {"database": {"old": None, "new": name}} if db is None else {}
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


def _identity(db):
    guid = db.get("database_guid")
    try:
        parsed = UUID(guid) if isinstance(guid, str) else None
    except ValueError:
        parsed = None
    if not parsed or not parsed.int or str(parsed) != guid.lower():
        raise _Refusal("Cannot verify database GUID")
    return [db["name"], db["database_id"], db["create_date"], guid]


def _execute(salt, statement, instance, db=None):
    # Session-owned in master: independent autocommit batches, never retry.
    # Administrators outside this protocol still require an exclusive window.
    parameters = None
    if db is not None:
        parameters = _identity(db)
        statement = """
DECLARE @rc int;
EXEC @rc = sys.sp_getapplock @Resource=N'saltext.mssql.lifecycle',
    @LockMode='Exclusive', @LockOwner='Session', @LockTimeout=0;
IF @rc IS NULL OR @rc < 0 THROW 51000, 'Database lifecycle busy', 1;
IF NOT EXISTS (
    SELECT 1 FROM sys.databases d
    JOIN sys.database_recovery_status r ON r.database_id = d.database_id
    WHERE d.name COLLATE Latin1_General_100_BIN2 = ? AND d.database_id = ?
      AND d.create_date = CONVERT(datetime, CONVERT(datetime2(6), ?, 126))
      AND r.database_guid = CONVERT(uniqueidentifier, ?)
) THROW 51000, 'Database identity changed', 1;
-- verified target
""" + statement + ";\nEXEC sys.sp_releaseapplock @Resource=N'saltext.mssql.lifecycle', @LockOwner='Session';"
    result = salt["win_mssql.execute"](statement, parameters=parameters, instance_name=instance, confirm=True)
    if result.get("result") is not True or "error" in result:
        raise _Refusal("Database modification failed; inspect before retrying")


def failure(status, message, changes=None):
    """Only a verified prefix belongs in changes, even when the last write is unknown."""
    kind = "uncertain" if status["uncertain"] else "partial" if changes else "failed"
    return _operation.outcome(kind, message, changes, stage=status["phase"], **status)


def reconcile(salt, name, *, mode, instance_name="MSSQLSERVER", settings={}, allow_drop=False, test=False):
    """Plan or apply one lifecycle request, reporting verified progress only on apply."""
    ret = dict(progress(test), name=name)
    changes = {}
    try:
        if type(test) is not bool or type(allow_drop) is not bool:
            raise _Refusal("test and allow_drop must be literal booleans")
        if mode not in ("present", "create", "alter", "drop"):
            raise _Refusal("Invalid database lifecycle mode")
        keys = {"owner", "collation", "recovery_model", "compatibility_level"}
        if (not isinstance(settings, dict) or settings.keys() - keys
                or None in settings.values() or (mode == "drop" and settings)):
            raise _Refusal("Invalid database settings")
        owner = settings.get("owner")
        if owner is not None:
            principal = _identifier(owner)
        recovery_model = settings.get("recovery_model")
        compatibility_level = settings.get("compatibility_level")
        collation = settings.get("collation")
        _local_server(instance_name)
        identifier = _identifier(name)
        desired, statements = {}, {}
        if collation is not None:
            if not isinstance(collation, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,128}", collation):
                raise _Refusal("Invalid collation")
            desired["collation"] = collation
        if recovery_model is not None:
            model = recovery_model.upper() if isinstance(recovery_model, str) else None
            if model not in {"SIMPLE", "FULL", "BULK_LOGGED"}:
                raise _Refusal("recovery_model must be SIMPLE, FULL, or BULK_LOGGED")
            desired["recovery_model"] = model
            statements["recovery_model"] = f"ALTER DATABASE {identifier} SET RECOVERY {model}"
        if compatibility_level is not None:
            level = _level(salt, compatibility_level, instance_name)
            desired["compatibility_level"] = level
            statements["compatibility_level"] = f"ALTER DATABASE {identifier} SET COMPATIBILITY_LEVEL = {level}"
        if owner is not None:
            desired["owner"] = owner
            statements["owner"] = f"ALTER AUTHORIZATION ON DATABASE::{identifier} TO {principal}"

        db = _read(salt, name, instance_name)
        if mode == "alter" and db is None:
            raise _Refusal("Cannot alter a missing database")
        if mode == "drop":
            if db is None and name.casefold() not in _SYSTEM:
                ret["phase"] = "noop"
                return _operation.outcome("noop", "Database is already absent", **ret)
            if not allow_drop:
                raise _Refusal("Dropping a database is destructive. Set allow_drop=True explicitly.")
            plan = {"database": {"old": name, "new": None}}
            action = "dropped"
        else:
            plan = _plan(name, db, desired)
            if not plan:
                ret["phase"] = "noop"
                return _operation.outcome("noop", "Database is already in the desired state", **ret)
            if mode == "create" and db is not None:
                raise _Refusal("Existing database differs; create cannot alter it")
            action = "created" if db is None else "updated"
        if name.casefold() in _SYSTEM or (db and db["database_id"] in _SYSTEM_IDS):
            raise _Refusal("System databases are protected")
        if db is not None:
            _identity(db)
        if test:
            ret["phase"] = "preview"
            return _operation.outcome("planned", f"Database would be {action}", plan, **ret)

        # Recheck at the write boundary. Separate provider calls are not atomic.
        current = _read(salt, name, instance_name)
        if db is not None:
            _same(db, current)
        elif current is not None:
            raise _Refusal("Database appeared before creation; inspect before retrying")
        if mode == "drop":
            ret.update(phase="write", uncertain=True)
            _execute(salt, f"DROP DATABASE {identifier}", instance_name, current)
            ret["phase"] = "verify"
            if _read(salt, name, instance_name) is not None:
                raise _Refusal("Cannot verify database removal")
            ret.update(phase="complete", uncertain=False)
            return _operation.outcome("applied", "Dropped database", plan, **ret)
        if current is None:
            suffix = f" COLLATE {collation}" if collation else ""
            ret.update(phase="write", uncertain=True)
            _execute(salt, f"CREATE DATABASE {identifier}{suffix}", instance_name)
            ret["phase"] = "verify"
            current = _read(salt, name, instance_name)
            if current is None or current["database_id"] in _SYSTEM_IDS:
                raise _Refusal("Cannot verify database creation")
            ret.update(phase="recheck", uncertain=False)
            changes["database"] = plan["database"]
            if collation and current.get("collation_name") == collation:
                changes["collation"] = plan["collation"]

        # Model defaults or an earlier ALTER can satisfy subsequent properties.
        for key, statement in statements.items():
            change = _plan(name, current, desired).get(key)
            if not change:
                continue
            ret.update(phase="write", uncertain=True)
            _execute(salt, statement, instance_name, current)
            ret["phase"] = "verify"
            after = _read(salt, name, instance_name)
            _same(current, after)
            if after.get(key) != change["new"]:
                raise _Refusal(f"Cannot verify {key}")
            ret.update(phase="recheck", uncertain=False)
            changes[key] = change
            current = after
        if _plan(name, current, desired):
            raise _Refusal("Database properties still differ")
        ret["phase"] = "complete" if changes else "noop"
        return _operation.outcome("applied" if changes else "noop", "Verified database", changes, **ret)
    except _Refusal as exc:
        return failure(ret, str(exc), changes)
    except Exception:
        return failure(ret, "Database operation failed; inspect before retrying", changes)
