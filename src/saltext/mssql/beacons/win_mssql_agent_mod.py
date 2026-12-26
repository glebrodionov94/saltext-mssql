"""Beacon for failed SQL Server Agent jobs."""
from __future__ import annotations
import logging
from saltext.mssql.utils._platform import is_windows

log = logging.getLogger(__name__)
__virtualname__ = "win_mssql_agent"

def __virtual__():
    if not is_windows():
        return False, "win_mssql_agent beacon is supported only on Windows"
    return __virtualname__

def validate(config):
    if not isinstance(config, list):
        return False, "Configuration for win_mssql_agent must be a list"
    options = {}
    for item in config:
        if not isinstance(item, dict):
            return False, "Each beacon option must be a dictionary"
        options.update(item)
    unknown = set(options) - {"instance_name", "include_disabled"}
    if unknown:
        return False, f"Unknown win_mssql_agent options: {sorted(unknown)}"
    return True, "Valid win_mssql_agent configuration"

def beacon(config):
    """Emit events when a job's latest recorded outcome becomes failure."""
    options = {}
    for item in config:
        if isinstance(item, dict):
            options.update(item)
    instance = options.get("instance_name", "MSSQLSERVER")
    include_disabled = bool(options.get("include_disabled", False))
    try:
        result = __salt__["win_mssql.agent_jobs"](instance_name=instance)
        if not result.get("result"):
            raise RuntimeError(result.get("error", "Unable to read SQL Agent jobs"))
        events = []
        for job in result.get("jobs", []):
            if not include_disabled and not job.get("enabled"):
                continue
            status = job.get("last_run_status")
            state = "failed" if status == 0 else "healthy"
            key = f"win_mssql_agent:{instance}:{job.get('name')}"
            previous = __context__.get(key)
            __context__[key] = state
            if state == "failed" and previous != state:
                events.append({
                    "tag": f"{instance}/job/{job.get('name')}/failed",
                    "instance_name": instance,
                    "job_name": job.get("name"),
                    "last_run_status": status,
                    "last_run_message": job.get("last_run_message"),
                })
        return events
    except Exception as exc:
        log.warning("Unable to evaluate SQL Agent beacon: %s", exc)
        return []
