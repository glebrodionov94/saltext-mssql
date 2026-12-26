"""Beacon for local SQL Server connectivity transitions."""
from __future__ import annotations
import logging
from saltext.mssql.utils._platform import is_windows

log = logging.getLogger(__name__)
__virtualname__ = "win_mssql_connection"

def __virtual__():
    if not is_windows():
        return False, "win_mssql_connection beacon is supported only on Windows"
    return __virtualname__

def validate(config):
    """Validate a Salt beacon configuration list."""
    if not isinstance(config, list):
        return False, "Configuration for win_mssql_connection must be a list"
    options = {}
    for item in config:
        if not isinstance(item, dict):
            return False, "Each beacon option must be a dictionary"
        options.update(item)
    unknown = set(options) - {"instance_name", "timeout", "emit_recovery"}
    if unknown:
        return False, f"Unknown win_mssql_connection options: {sorted(unknown)}"
    try:
        if int(options.get("timeout", 5)) < 1:
            return False, "timeout must be at least 1 second"
    except (TypeError, ValueError):
        return False, "timeout must be an integer"
    return True, "Valid win_mssql_connection configuration"

def beacon(config):
    """Emit events only when local SQL Server connectivity changes."""
    options = {}
    for item in config:
        if isinstance(item, dict):
            options.update(item)
    instance_name = options.get("instance_name", "MSSQLSERVER")
    timeout = int(options.get("timeout", 5))
    emit_recovery = bool(options.get("emit_recovery", True))
    key = f"win_mssql_connection:{instance_name}"
    try:
        status = __salt__["win_mssql.ping"](instance_name=instance_name, timeout=timeout)
        current = "up" if status.get("result") and status.get("connected") else "down"
        previous = __context__.get(key)
        __context__[key] = current
        if previous is None or previous == current:
            return []
        if current == "up" and not emit_recovery:
            return []
        return [{
            "tag": f"{instance_name}/{current}",
            "instance_name": instance_name,
            "status": current,
            "previous_status": previous,
            "latency_ms": status.get("latency_ms"),
            "error": status.get("error"),
        }]
    except Exception as exc:
        log.warning("Unable to evaluate SQL Server connectivity beacon: %s", exc)
        return []
