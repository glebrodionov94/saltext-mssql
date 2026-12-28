"""Beacon for stale or missing native SQL Server backups."""
from __future__ import annotations
import re
from datetime import datetime

from saltext.mssql.utils import _monitoring
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_backup"

def __virtual__():
    if not is_windows():
        return False, "win_mssql_backup beacon is supported only on Windows"
    return __virtualname__

def _options(config):
    return _monitoring.history_options(__virtualname__, config, database_name=None,
                                       full_max_age=86400, log_max_age=1800, emit_recovery=True)


def validate(config):
    try:
        _options(config)
    except ValueError as exc:
        return False, str(exc)
    return True, f"Valid {__virtualname__} configuration"


def _check_rows(rows, database):
    # Validate the entire read before committing any transition to Salt context.
    if not isinstance(rows, list) or (database and len(rows) > 1):
        raise ValueError("Invalid database inventory")
    seen = set()
    for row in rows:
        name = row["database_name"]
        if not isinstance(name, str) or not name.strip() or name in seen:
            raise ValueError("Invalid database identity")
        if database and database.casefold() != name.casefold():
            raise ValueError("Unexpected database identity")
        seen.add(name)
        model = row["recovery_model"]
        if row["state"] != "ONLINE" or model not in ("FULL", "BULK_LOGGED", "SIMPLE"):
            continue
        for prefix in ("full",) if model == "SIMPLE" else ("full", "log"):
            age, finish = row[prefix + "_age"], row[prefix + "_finish"]
            if age is None and finish is None:
                continue
            if type(age) is not int or age < 0:
                raise ValueError("Invalid backup age")
            if not isinstance(finish, str) or not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?)?", finish
            ):
                raise ValueError("Invalid backup finish")
            datetime.fromisoformat(finish)


def _transition(events, options, database, kind, status, **details):
    instance = options["instance_name"]
    scope = (options["_beacon_name"], options["database_name"])
    recover = options["emit_recovery"]
    key = f"win_mssql_backup:{(scope, instance, database, kind)!r}"
    previous = __context__.get(key)
    __context__[key] = status
    if previous == status or (status == "healthy" and (previous is None or not recover)):
        return
    events.append({
        "tag": f"{instance}/{database or '*'}/{kind.lower()}/{status}",
        "instance_name": instance, "database_name": database, "backup_type": kind,
        "status": status, "previous_status": previous, **details,
    })


def beacon(config):
    """Emit independent Full and Log incidents, preserving them across failed reads."""
    try:
        options = _options(config)
    except ValueError:
        return []
    instance = options.get("instance_name", "MSSQLSERVER")
    database = options.get("database_name")
    events = []
    try:
        ready, result = _monitoring.read_sample("backup", options, __context__, __salt__)
        if not ready:
            return []
        rows = result.get("databases")
        if result.get("result") is not True:
            raise ValueError("History unavailable")
        _check_rows(rows, database)
    except Exception:
        _transition(events, options, database, "History", "unavailable")
        return events
    _transition(events, options, database, "History", "healthy")
    if database and not rows:
        _transition(events, options, database, "Database", "unavailable")
    for row in rows:
        name = database or row["database_name"]
        model = row["recovery_model"]
        online = row["state"] == "ONLINE" and model in ("FULL", "BULK_LOGGED", "SIMPLE")
        _transition(events, options, name, "Database", "healthy" if online else "unavailable")
        if not online:
            continue
        for kind in ("Full", "Log"):
            if kind == "Log" and model == "SIMPLE":
                _transition(events, options, name, kind, "healthy", reason="not_applicable")
                continue
            prefix = kind.lower()
            limit = options[prefix + "_max_age"]
            age = row[prefix + "_age"]
            status = "missing" if age is None else ("stale" if age > limit else "healthy")
            _transition(events, options, name, kind, status, age_seconds=age,
                        max_age_seconds=limit, last_backup=row[prefix + "_finish"])
    return events
