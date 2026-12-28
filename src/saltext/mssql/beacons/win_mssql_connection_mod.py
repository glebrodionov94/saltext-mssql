"""Beacon for local SQL Server connectivity transitions."""
from __future__ import annotations
import math
from saltext.mssql.utils import _monitoring
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_connection"

def __virtual__():
    if not is_windows():
        return False, "win_mssql_connection beacon is supported only on Windows"
    return __virtualname__


def _options(config):
    return _monitoring.history_options(__virtualname__, config, emit_recovery=True,
                                       emit_initial_down=False)


def validate(config):
    """Validate Salt metadata, local selector, strict flags and bounded timeout."""
    try:
        _options(config)
    except ValueError as exc:
        return False, str(exc)
    return True, "Valid win_mssql_connection configuration"


def beacon(config):
    """Report connectivity changes and optionally an initial failed probe."""
    try:
        options = _options(config)
    except ValueError:
        return []
    ready, sample = _monitoring.read_sample("connection", options, __context__, __salt__)
    if not ready:
        return []
    instance = options["instance_name"]
    key = f"win_mssql_connection:{options['_beacon_name']}:{instance}"
    up = isinstance(sample, dict) and sample.get("result") is True and sample.get("connected") is True
    current = "up" if up else "down"
    previous = __context__.get(key)
    __context__[key] = current
    if previous == current or (previous is None and (up or not options["emit_initial_down"])):
        return []
    if up and not options["emit_recovery"]:
        return []
    latency = sample.get("latency_ms") if isinstance(sample, dict) else None
    if type(latency) not in (int, float) or not 0 <= latency < math.inf:
        latency = None
    return [{
        "tag": f"{instance}/{current}", "instance_name": instance,
        "status": current, "previous_status": previous, "latency_ms": latency,
        "error": None if up else "SQL Server connectivity probe failed",
    }]
