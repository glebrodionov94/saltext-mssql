"""Guard one-shot local SQL Agent requests without reading job step text."""

from contextlib import closing
from uuid import UUID

from saltext.mssql.utils._agent_plans import _text
from saltext.mssql.utils._connection import _local_server

_PROCEDURES = {"start_job": "dbo.sp_start_job", "stop_job": "dbo.sp_stop_job"}

# Use the same projection at preview and immediately before dispatch. Include
# the request timestamp so a replacement run cannot silently inherit a stop.
_SNAPSHOT = """
    SELECT j.name, j.job_id, j.enabled, j.version_number, a.session_id,
           svc.process_id, s.agent_start_date, CASE WHEN svc.last_startup_time IS NULL THEN 1 ELSE 0 END AS check_pid,
           COALESCE((SELECT MAX(h.instance_id) FROM dbo.sysjobhistory h
                     WHERE h.job_id = j.job_id AND h.step_id = 0), 0) AS history_id,
           CASE WHEN a.stop_execution_date IS NOT NULL THEN 0
                WHEN a.start_execution_date IS NOT NULL THEN 1
                WHEN a.run_requested_date IS NOT NULL THEN 2 ELSE 0 END AS active,
           CONVERT(varchar(23), a.run_requested_date, 121) AS requested,
           CONVERT(varchar(23), a.start_execution_date, 121) AS started
    FROM dbo.sysjobs j
    JOIN dbo.sysjobactivity a ON a.job_id = j.job_id
    JOIN dbo.syssessions s ON s.session_id = a.session_id
    CROSS JOIN sys.dm_server_services svc
    WHERE j.originating_server_id = 0
      AND EXISTS (SELECT 1 FROM dbo.sysjobservers t WHERE t.job_id = j.job_id AND t.server_id = 0)
      AND NOT EXISTS (SELECT 1 FROM dbo.sysjobservers t
                      WHERE t.job_id = j.job_id AND t.server_id <> 0)
      AND a.session_id = (SELECT MAX(session_id) FROM dbo.syssessions)
      AND (svc.last_startup_time IS NULL OR s.agent_start_date >= CONVERT(datetime, svc.last_startup_time))
      AND svc.status = 4 AND UPPER(svc.filename) LIKE '%SQLAGENT.EXE%'
"""


def validate(name, instance_name, confirm, test):
    _text(name, "name")
    _local_server(instance_name)
    if type(confirm) is not bool or type(test) is not bool or not (test or confirm):
        raise ValueError


def inspect_job(conn, query, action, name):
    """Require both explicit procedure access and full Agent visibility."""
    (access,) = query(
        conn,
        """SELECT HAS_PERMS_BY_NAME(?, 'OBJECT', 'EXECUTE') AS can_execute,
                  IS_SRVROLEMEMBER('sysadmin') AS is_admin""",
        (_PROCEDURES[action],),
    )["rows"]
    if access != {"can_execute": 1, "is_admin": 1}:
        raise PermissionError
    (job,) = query(conn, _SNAPSHOT + " AND j.name = ?", (name,))["rows"]
    if job["name"] != name or job["active"] != int(action == "stop_job"):
        raise ValueError
    if action == "start_job" and job["enabled"] != 1:
        raise ValueError
    for key in ("session_id", "process_id", "version_number", "history_id"):
        if type(job[key]) is not int or job[key] < (0 if key == "history_id" else 1):
            raise ValueError
    if job['check_pid'] == 1:
        # Agent can lack a startup timestamp in dm_server_services on SQL 2019.
        from datetime import datetime
        import psutil
        process = psutil.Process(job['process_id'])
        if process.name().lower() != 'sqlagent.exe' or datetime.fromtimestamp(process.create_time()) > datetime.fromisoformat(job['agent_start_date']):
            raise ValueError
    elif job['check_pid'] != 0:
        raise ValueError
    job_id = str(UUID(job["job_id"]))
    if job_id != job["job_id"].lower():
        raise ValueError
    return dict(job, job_id=job_id)


def submit(conn, action, job):
    """Recheck on the server in the dispatch batch, never retry a lost reply."""
    sql = f"""
        SET NOCOUNT ON;
        DECLARE @id uniqueidentifier = ?, @name nvarchar(128) = ?, @rc int;
        IF NOT EXISTS (
            SELECT 1 FROM ({_SNAPSHOT}) AS current_job
            WHERE job_id = @id AND CONVERT(varbinary(256), name) = CONVERT(varbinary(256), @name)
              AND version_number = ? AND enabled = ? AND process_id = ? AND session_id = ?
              AND history_id = ? AND active = ?
              AND ISNULL(requested, '') = ? AND ISNULL(started, '') = ?
        ) THROW 50000, 'SQL Agent or job changed', 1;
        EXEC @rc = {_PROCEDURES[action]} @job_id = @id;
        IF ISNULL(@rc, 1) <> 0 THROW 50000, 'SQL Agent request failed', 1;
    """
    params = (
        job["job_id"],
        job["name"],
        job["version_number"],
        job["enabled"],
        job["process_id"],
        job["session_id"],
        job["history_id"],
        job["active"],
        job["requested"] or "",
        job["started"] or "",
    )
    with closing(conn.cursor()) as cursor:
        cursor.execute(sql, params)
        while cursor.nextset():
            pass
