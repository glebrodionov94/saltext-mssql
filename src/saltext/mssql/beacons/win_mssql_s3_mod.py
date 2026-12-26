"""Beacon for native S3 backup recency using SQL Server msdb metadata only."""
from __future__ import annotations
import logging
from datetime import datetime, timezone
from saltext.mssql.utils._platform import is_windows

log = logging.getLogger(__name__)
__virtualname__ = "win_mssql_s3"

def __virtual__():
    if not is_windows():
        return False, "win_mssql_s3 beacon is supported only on Windows"
    return __virtualname__

def validate(config):
    if not isinstance(config, list):
        return False, "Configuration for win_mssql_s3 must be a list"
    options = {}
    for item in config:
        if not isinstance(item, dict):
            return False, "Each beacon option must be a dictionary"
        options.update(item)
    unknown = set(options) - {"instance_name", "database_name", "max_age", "emit_recovery"}
    if unknown:
        return False, f"Unknown win_mssql_s3 options: {sorted(unknown)}"
    try:
        if int(options.get("max_age", 86400)) < 1:
            return False, "max_age must be positive seconds"
    except (TypeError, ValueError):
        return False, "max_age must be integer seconds"
    return True, "Valid win_mssql_s3 configuration"

def beacon(config):
    """Check only SQL Server backup history; never call an S3 endpoint."""
    options = {}
    for item in config:
        if isinstance(item, dict):
            options.update(item)
    instance = options.get("instance_name", "MSSQLSERVER")
    database = options.get("database_name")
    max_age = int(options.get("max_age", 86400))
    emit_recovery = bool(options.get("emit_recovery", True))
    try:
        result = __salt__["win_mssql.backup_history"](
            database_name=database, instance_name=instance, limit=1000
        )
        if not result.get("result"):
            raise RuntimeError(result.get("error", "Unable to read backup history"))
        backups = [
            row for row in result.get("backups", [])
            if str(row.get("physical_device_name", "")).lower().startswith("s3://")
        ]
        latest = max(backups, key=lambda row: row.get("backup_finish_date") or "", default=None)
        value = latest.get("backup_finish_date") if latest else None
        finished = datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None
        if finished and finished.tzinfo is None:
            finished = finished.replace(tzinfo=datetime.now().astimezone().tzinfo)
        finished = finished.astimezone(timezone.utc) if finished else None
        age = int((datetime.now(timezone.utc) - finished).total_seconds()) if finished else None
        status = "missing" if finished is None else ("stale" if age > max_age else "healthy")
        key = f"win_mssql_s3:{instance}:{database or '*'}"
        previous = __context__.get(key)
        __context__[key] = status
        if previous == status or (previous is None and status == "healthy"):
            return []
        if status == "healthy" and not emit_recovery:
            return []
        return [{
            "tag": f"{instance}/{database or '*'}/s3-backup/{status}",
            "instance_name": instance,
            "database_name": database,
            "status": status,
            "previous_status": previous,
            "age_seconds": age,
            "max_age_seconds": max_age,
            "last_backup": value,
        }]
    except Exception as exc:
        log.warning("Unable to evaluate native S3 backup beacon: %s", exc)
        return []
