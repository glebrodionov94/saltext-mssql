"""Beacon for stale or missing native SQL Server backups."""
from __future__ import annotations
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_backup"

def __virtual__():
    if not is_windows():
        return False, "win_mssql_backup beacon is supported only on Windows"
    return __virtualname__

def validate(config):
    if not isinstance(config, list):
        return False, "Configuration for win_mssql_backup must be a list"
    options = {}
    for item in config:
        if not isinstance(item, dict):
            return False, "Each beacon option must be a dictionary"
        options.update(item)
    allowed = {"instance_name", "database_name", "full_max_age", "log_max_age", "emit_recovery"}
    unknown = set(options) - allowed
    if unknown:
        return False, f"Unknown win_mssql_backup options: {sorted(unknown)}"
    try:
        if int(options.get("full_max_age", 86400)) < 1 or int(options.get("log_max_age", 1800)) < 1:
            return False, "Backup age thresholds must be positive seconds"
    except (TypeError, ValueError):
        return False, "Backup age thresholds must be integer seconds"
    return True, "Valid win_mssql_backup configuration"

def _transition(events, instance, database, kind, status, recover, **details):
    key = f"win_mssql_backup:{(instance, database, kind)!r}"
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
    options = {}
    for item in config:
        if isinstance(item, dict):
            options.update(item)
    instance = options.get("instance_name", "MSSQLSERVER")
    database = options.get("database_name")
    recover = options.get("emit_recovery", True)
    events = []
    try:
        result = __salt__["win_mssql.backup_freshness"](database_name=database, instance_name=instance)
        rows = result.get("databases")
        if not result.get("result") or not isinstance(rows, list):
            raise ValueError("History unavailable")
    except Exception:
        _transition(events, instance, database, "History", "unavailable", recover)
        return events
    _transition(events, instance, database, "History", "healthy", recover)
    if database and not rows:
        _transition(events, instance, database, "Database", "unavailable", recover)
    for row in rows:
        name = row["database_name"]
        model = row["recovery_model"]
        online = row["state"] == "ONLINE" and model in ("FULL", "BULK_LOGGED", "SIMPLE")
        _transition(events, instance, name, "Database", "healthy" if online else "unavailable", recover)
        if not online:
            continue
        for kind, default in (("Full", 86400), ("Log", 1800)):
            if kind == "Log" and model == "SIMPLE":
                _transition(events, instance, name, kind, "healthy", recover, reason="not_applicable")
                continue
            prefix = kind.lower()
            limit = int(options.get(prefix + "_max_age", default))
            age = row[prefix + "_age"]
            status = "missing" if age is None else ("stale" if age > limit else "healthy")
            _transition(events, instance, name, kind, status, recover, age_seconds=age,
                        max_age_seconds=limit, last_backup=row[prefix + "_finish"])
    return events
