"""Beacon for failed SQL Server Agent jobs."""
from __future__ import annotations
import logging
from saltext.mssql.utils import _monitoring
from saltext.mssql.utils._platform import is_windows

log = logging.getLogger(__name__)
__virtualname__ = "win_mssql_agent"

def __virtual__():
    if not is_windows():
        return False, "win_mssql_agent beacon is supported only on Windows"
    return __virtualname__

def _options(config):
    return _monitoring.history_options(__virtualname__, config, include_disabled=False)


def validate(config):
    try:
        _options(config)
    except ValueError as exc:
        return False, str(exc)
    return True, f"Valid {__virtualname__} configuration"


def beacon(config):
    """Emit one failure per job until a confirmed successful outcome."""
    try:
        options = _options(config)
    except ValueError:
        return []
    instance = options.get("instance_name", "MSSQLSERVER")
    scope = options.get("_beacon_name", __virtualname__)
    try:
        result = __salt__["win_mssql.agent_jobs"](instance_name=instance)
        if result.get("result") is not True or not isinstance(result.get("jobs"), list):
            return []
    except Exception:
        log.warning("Unable to evaluate SQL Agent beacon")
        return []
    jobs = {}
    for job in result["jobs"]:
        if not isinstance(job, dict):
            continue
        name = job.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        jobs[name] = None if name in jobs else job
    events = []
    for name, job in jobs.items():
        if job is None:  # Conflicting outcomes for one identity.
            continue
        enabled = job.get("enabled")
        if type(enabled) not in (bool, int) or enabled not in (0, 1):
            continue
        if not enabled and not options.get("include_disabled", False):
            continue
        status = job.get("last_run_status")
        if type(status) is not int or status not in (0, 1):
            continue
        key = f"win_mssql_agent:{(scope, instance, name)!r}"
        if status == 1:
            __context__.pop(key, None)
        elif key not in __context__:
            __context__[key] = "failed"
            events.append({
                "tag": f"{instance}/job/{name}/failed",
                "instance_name": instance,
                "job_name": name,
                "last_run_status": status,
                "last_run_message": job.get("last_run_message"),
            })
    return events
