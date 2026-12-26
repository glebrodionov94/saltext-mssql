"""Beacon for stale or missing native SQL Server backups."""
from __future__ import annotations
import logging
from datetime import datetime, timezone
from saltext.mssql.utils._platform import is_windows

log = logging.getLogger(__name__)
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

def _as_utc(value):
    if not value:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return parsed.astimezone(timezone.utc)

def beacon(config):
    """Emit transitions when Full or Log backup age exceeds configured limits."""
    options = {}
    for item in config:
        if isinstance(item, dict):
            options.update(item)
    instance = options.get("instance_name", "MSSQLSERVER")
    database = options.get("database_name")
    full_limit = int(options.get("full_max_age", 86400))
    log_limit = int(options.get("log_max_age", 1800))
    emit_recovery = bool(options.get("emit_recovery", True))
    try:
        result = __salt__["win_mssql.backup_history"](
            database_name=database, instance_name=instance, limit=500
        )
        if not result.get("result"):
            raise RuntimeError(result.get("error", "Unable to read SQL Server backup history"))
        now = datetime.now(timezone.utc)
        events = []
        backups = result.get("backups", [])
        for backup_type, limit in (("Full", full_limit), ("Log", log_limit)):
            matches = [row for row in backups if row.get("backup_type") == backup_type]
            latest = max(matches, key=lambda row: row.get("backup_finish_date") or "", default=None)
            finished = _as_utc(latest.get("backup_finish_date")) if latest else None
            age = int((now - finished).total_seconds()) if finished else None
            status = "missing" if finished is None else ("stale" if age > limit else "healthy")
            key = f"win_mssql_backup:{instance}:{database or '*'}:{backup_type}"
            previous = __context__.get(key)
            __context__[key] = status
            if previous == status or (previous is None and status == "healthy"):
                continue
            if status == "healthy" and not emit_recovery:
                continue
            events.append({
                "tag": f"{instance}/{database or '*'}/{backup_type.lower()}/{status}",
                "instance_name": instance,
                "database_name": database,
                "backup_type": backup_type,
                "status": status,
                "previous_status": previous,
                "age_seconds": age,
                "max_age_seconds": limit,
                "last_backup": latest.get("backup_finish_date") if latest else None,
            })
        return events
    except Exception as exc:
        log.warning("Unable to evaluate SQL Server backup beacon: %s", exc)
        return []
