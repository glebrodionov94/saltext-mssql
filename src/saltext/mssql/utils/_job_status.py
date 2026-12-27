"""Read a local Agent job and its two newest summary IDs in one cursor."""

import time
from contextlib import closing
from datetime import datetime
from uuid import UUID

from saltext.mssql.utils._agent_plans import _number
from saltext.mssql.utils._agent_plans import _text

# Resolve the session independently of activity: a job with no current row
# must never fall back to a running row left by a previous Agent process.
_SQL = """
SELECT CONVERT(char(36), j.job_id) AS job_id, s.session_id,
       a.run_requested_date AS requested, a.start_execution_date AS started,
       a.stop_execution_date AS stopped, a.run_requested_source AS source,
       a.job_history_id AS linked, h.instance_id AS latest, h.run_status AS outcome,
       (SELECT MAX(p.instance_id) FROM dbo.sysjobhistory p
        WHERE p.job_id = j.job_id AND p.step_id = 0 AND p.instance_id < h.instance_id) AS previous,
       CASE WHEN h.run_date = CONVERT(int, CONVERT(char(8), a.start_execution_date, 112))
             AND h.run_time = CONVERT(int, REPLACE(CONVERT(char(8), a.start_execution_date, 108),
                                                   ':', '')) THEN 1 ELSE 0 END AS same_start
FROM dbo.sysjobs j
CROSS JOIN dbo.syssessions s
JOIN dbo.sysjobactivity a ON a.job_id = j.job_id AND a.session_id = s.session_id
OUTER APPLY (
    SELECT TOP (1) instance_id, run_date, run_time, run_status FROM dbo.sysjobhistory
    WHERE job_id = j.job_id AND step_id = 0 ORDER BY instance_id DESC
) h
WHERE j.name = ? AND j.originating_server_id = 0
  AND s.session_id = (SELECT MAX(session_id) FROM dbo.syssessions)
  AND (a.run_requested_date IS NULL OR a.run_requested_date >= s.agent_start_date)
  AND EXISTS (SELECT 1 FROM dbo.sysjobservers WHERE job_id = j.job_id AND server_id = 0)
  AND NOT EXISTS (SELECT 1 FROM dbo.sysjobservers WHERE job_id = j.job_id AND server_id <> 0)
  AND EXISTS (SELECT 1 FROM sys.dm_server_services WHERE status = 4
              AND servicename = N'SQL Server Agent (' +
                  COALESCE(CONVERT(nvarchar(128), SERVERPROPERTY('InstanceName')), N'MSSQLSERVER')
                  + N')')
"""
_OUTCOMES = {0: "failed", 1: "succeeded", 3: "canceled"}
_UNAVAILABLE = {"result": False, "error": "Missing or ambiguous local Agent job activity"}


def _read(name, instance, pillar, connect, query, seconds):
    with closing(connect(instance, pillar, min(seconds, 10), "msdb")) as conn:
        conn.timeout = min(seconds, 10)
        row, = query(conn, _SQL, (name,))["rows"]
    job = str(UUID(row["job_id"]))
    session = row["session_id"]
    _number(session, "session", 1)
    for key in ("latest", "previous", "linked"):
        if row[key] is not None:
            _number(row[key], key, 1)
    request, start, stop = row["requested"], row["started"], row["stopped"]
    for stamp in (request, start, stop):
        if stamp is not None:
            datetime.fromisoformat(stamp)
    if request and str(row["source"]) not in ("1", "2", "3", "4", "6"):
        raise ValueError("Unknown Agent request source")
    if (start and (not request or start < request)) or (stop and (not start or stop < start)):
        raise ValueError("Inconsistent Agent timestamps")
    status = "idle"
    if request:
        status = "running" if start else "queued"
    if stop:
        status = "unknown"
        if row["latest"] and row["linked"] == row["latest"] and row["same_start"] == 1:
            _number(row["outcome"], "outcome", 0, 4)
            status = _OUTCOMES.get(row["outcome"], "unknown")
    info = {"job_id": job, "session_id": session, "status": status,
            "requested": request, "started": start, "stopped": stop}
    if status in ("running", "queued") and str(row["source"]) == "4":
        info["run_id"] = f"{job}:{session}:{row['latest'] or 0}"
    return row, info


def status(name, instance, pillar, connect, query):
    try:
        _text(name, "name", 128)
        _text(instance, "instance_name", 128)
        _, info = _read(name, instance, pillar, connect, query, 10)
        return {"result": True, **info}
    except Exception:
        return _UNAVAILABLE.copy()


def _token(value):
    _text(value, "run_id", 58)
    job, session, baseline = value.split(":")
    identity = str(UUID(job)), int(session), int(baseline)
    _number(identity[1], "session", 1)
    _number(identity[2], "baseline")
    if value.lower() != ":".join(map(str, identity)):
        raise ValueError("Invalid run_id")
    return identity


def _poll(read, timeout, interval, target):
    deadline = time.monotonic() + timeout
    observed = None
    manual = target is not None
    remaining = timeout
    while remaining > 0:
        row, info = read(max(1, int(remaining)))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        identity = info["job_id"], info["session_id"]
        latest = row["latest"] or 0
        active = info["status"] in ("running", "queued")
        if target is None:
            if not active:
                return {"result": False, "error": "No active Agent run to follow"}
            target = (*identity, latest)
        baseline = target[2]
        if identity != target[:2] or latest < baseline:
            return _UNAVAILABLE.copy()

        # An unchanged summary may be the previous successful run. Before
        # activity appears it proves neither acceptance nor completion.
        if active or observed or latest > baseline:
            if manual and str(row["source"]) != "4":
                return _UNAVAILABLE.copy()
            if observed and (
                observed["source"] != row["source"]
                or observed["requested"] != info["requested"]
                or (observed["started"] and observed["started"] != info["started"])
            ):
                return _UNAVAILABLE.copy()
            if active:
                if latest != baseline:
                    return _UNAVAILABLE.copy()
                observed = row
            else:
                if (latest <= baseline or (row["previous"] or 0) != baseline
                        or info["status"] not in _OUTCOMES.values()):
                    return _UNAVAILABLE.copy()
                return {"result": info["status"] == "succeeded", "history_id": latest, **info}
        time.sleep(min(interval, remaining))
        remaining = deadline - time.monotonic()
    return {"result": False, "error": "Agent job wait timeout; completion not verified"}


def wait(name, instance, timeout, interval, run_id, pillar, connect, query):
    try:
        _text(name, "name", 128)
        _text(instance, "instance_name", 128)
        _number(timeout, "timeout", 1, 86400)
        _number(interval, "interval", 1, 86400)
        target = None if run_id is None else _token(run_id)
    except ValueError:
        return {"result": False, "error": "Invalid Agent job, run_id or polling bounds"}

    def read(seconds):
        return _read(name, instance, pillar, connect, query, seconds)

    try:
        return _poll(read, timeout, interval, target)
    except Exception:
        return _UNAVAILABLE.copy()
