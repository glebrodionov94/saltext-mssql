"""Beacon for native S3 backup recency using SQL Server msdb metadata only."""
from __future__ import annotations
from datetime import datetime, timezone
from saltext.mssql.utils import _monitoring
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_s3"

def __virtual__():
    if not is_windows():
        return False, "win_mssql_s3 beacon is supported only on Windows"
    return __virtualname__

def _options(config):
    return _monitoring.history_options(__virtualname__, config, database_name=None,
                                       max_age=86400, emit_recovery=True, emit_unavailable=False)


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
    key = f"win_mssql_s3:{(options['_beacon_name'], instance, database)!r}"
    previous = __context__.get(key)
    ready, result = _monitoring.read_sample("s3", options, __context__, __salt__)
    if not ready:
        return []
    try:
        rows = result.get("backups")
        if result.get("result") is not True or not isinstance(rows, list):
            raise ValueError
        latest = next((row for row in rows if row["device_prefix"].lower() == "s3://"), None)
        if latest is None:
            if len(rows) >= 1000:
                raise ValueError  # An older S3 backup may be outside the window.
            value = age = None
            status = "missing"
        else:
            value = latest["backup_finish_date"]
            finished = datetime.fromisoformat(value.replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - finished.astimezone(timezone.utc)).total_seconds()
            if age < 0:
                raise ValueError
            status = "stale" if age > max_age else "healthy"
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError):
        if not options["emit_unavailable"] or __context__.get(key + ":outage"):
            return []
        __context__[key + ":outage"] = True
        status = "unavailable"
        value = age = None
    else:
        __context__[key + ":outage"] = False
        __context__[key] = status
        if previous == status or (status == "healthy" and (previous is None or not emit_recovery)):
            return []
    return [{
        "tag": f"{instance}/{database or '*'}/s3-backup/{status}",
        "instance_name": instance, "database_name": database,
        "status": status, "previous_status": previous, "age_seconds": age,
        "max_age_seconds": max_age, "last_backup": value,
    }]
