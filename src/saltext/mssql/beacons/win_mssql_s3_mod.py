"""Beacon for native S3 backup recency using SQL Server msdb metadata only."""
from __future__ import annotations
import logging
from datetime import datetime, timezone
from saltext.mssql.utils import _monitoring
from saltext.mssql.utils._platform import is_windows

log = logging.getLogger(__name__)
__virtualname__ = "win_mssql_s3"

def __virtual__():
    if not is_windows():
        return False, "win_mssql_s3 beacon is supported only on Windows"
    return __virtualname__

def _options(config):
    return _monitoring.history_options(__virtualname__, config, database_name=None,
                                       max_age=86400, emit_recovery=True)


def validate(config):
    try:
        _options(config)
    except ValueError as exc:
        return False, str(exc)
    return True, f"Valid {__virtualname__} configuration"


def beacon(config):
    """Check only SQL Server backup history; never call an S3 endpoint."""
    try:
        options = _options(config)
    except ValueError:
        return []
    instance = options["instance_name"]
    database = options["database_name"]
    max_age = options["max_age"]
    emit_recovery = options["emit_recovery"]
    limit = 1000
    try:
        result = __salt__["win_mssql.backup_history"](
            database_name=database, instance_name=instance, limit=limit
        )
        rows = result.get("backups")
        if result.get("result") is not True or not isinstance(rows, list):
            return []
        # backup_history orders by finish time descending, not by ISO string.
        latest = next((row for row in rows
                       if row["physical_device_name"].lower().startswith("s3://")), None)
        if latest is None:
            if len(rows) >= limit:
                return []  # Older S3 history may be outside the window.
            value = age = None
            status = "missing"
        else:
            value = latest["backup_finish_date"]
            finished = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - finished.astimezone(timezone.utc)).total_seconds()
            if age < 0:
                return []
            status = "stale" if age > max_age else "healthy"
        key = f"win_mssql_s3:{(options['_beacon_name'], instance, database)!r}"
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
    except Exception:
        log.warning("Unable to evaluate native S3 backup beacon")
        return []
