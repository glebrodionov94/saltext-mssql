"""Transactional SQL Agent policies for native backups. Never start a job."""

import re
from contextlib import closing
from urllib.parse import urlsplit

from saltext.mssql.modules import win_mssql_agent_mod as _agent
from saltext.mssql.utils import _agent_plans as _plans
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows
from saltext.mssql.utils._sql import quote_identifier

__virtualname__ = "win_mssql_backup_policy"


def __virtual__():
    if not is_windows():
        return False, "Backup policies require a Windows Minion"
    return __virtualname__


def _command(database, destination, backup_type, copy_only, recovery, instance):
    """Use a fresh device per execution, including on SQL-native S3."""
    _plans._text(database, "database")
    _plans._text(destination, "destination", 218)
    if "$(" in database or type(copy_only) is not bool:
        raise ValueError("Invalid database or copy_only")
    if backup_type not in ("full", "log", "differential"):
        raise ValueError("Unsupported backup type")
    if recovery not in ("FULL", "BULK_LOGGED", "SIMPLE"):
        raise ValueError("Unknown recovery model")
    if backup_type == "log" and recovery == "SIMPLE":
        raise ValueError("Log backup requires FULL or BULK_LOGGED recovery")
    if backup_type == "differential" and copy_only:
        raise ValueError("Differential backups cannot be copy-only")
    if destination.startswith("s3://"):
        url = urlsplit(destination)
        if (not re.fullmatch(r"s3://[A-Za-z0-9.-]+(?::[0-9]+)?/[a-z0-9.-]{3,63}/[\w./-]+",
                             destination, re.ASCII) or url.port == 0):
            raise ValueError("Require a credential-free SQL-native S3 prefix")
        caps = __salt__["win_mssql_backup.capabilities"](instance)
        if not caps.get("result") or caps.get("s3_backup_supported") is not True:
            raise ValueError("Native S3 unsupported")
        device = "URL"
        parts = url.path[1:].split("/")
    else:
        if not re.fullmatch(r"[A-Za-z]:\\[\w. \\-]+", destination):
            raise ValueError("Require a local drive and backup prefix")
        device = "DISK"
        parts = destination[3:].split("\\")
    if any(not part or part.endswith((".", " ")) for part in parts):
        raise ValueError("Invalid backup prefix")
    kind = "LOG" if backup_type == "log" else "DATABASE"
    suffix = ".trn" if backup_type == "log" else ".bak"
    options = "CHECKSUM"
    if backup_type == "differential":
        options += ", DIFFERENTIAL"
    if copy_only:
        options += ", COPY_ONLY"
    return (
        f"DECLARE @file nvarchar(259) = N'{destination}-' + CONVERT(nvarchar(36), NEWID()) + N'{suffix}';\n"
        f"BACKUP {kind} {quote_identifier(database)} TO {device} = @file WITH {options};"
    )


_STEP = "saltext.mssql: native backup v1"


def _owned(conn, name):
    _plans._text(name, "policy", 90)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError("Invalid policy name")
    job = "Salt backup: " + name
    marker = "saltext.mssql.backup/v1:" + name
    current = _plans._job(conn, job)
    if current:
        if current["description"] != marker or current["start_step_id"] != 1:
            raise ValueError("Foreign or modified job")
        # _one rejects extra steps. Never adopt another step or execution identity.
        step = _plans._one(conn, """
            SELECT s.step_name, s.subsystem, s.database_user_name, s.output_file_name
            FROM dbo.sysjobsteps s WITH (HOLDLOCK)
            JOIN dbo.sysjobs j ON j.job_id = s.job_id WHERE j.name = ?
        """, job)
        if step and (step["step_name"] != _STEP or step["subsystem"] != "TSQL"
                     or step.get("database_user_name") or step.get("output_file_name")):
            raise ValueError("Foreign step")
    return job, marker, current


def _merge(plan, key, part):
    if part.changes:
        plan.changes[key] = part.changes
        plan.calls.extend(part.calls)


def _link(conn, job):
    return _plans._one(conn, """
        SELECT x.schedule_id FROM dbo.sysjobschedules x WITH (HOLDLOCK)
        JOIN dbo.sysjobs j ON j.job_id = x.job_id WHERE j.name = ?
    """, job)


def _policy(conn, ensure, name, database, destination, backup_type, copy_only, enabled, instance_name):
    job, marker, current = _owned(conn, name)
    plan = _plans.Plan(None)
    if ensure == "absent":
        if current and _link(conn, job):
            raise ValueError("Remove schedule first")
        _merge(plan, "job", _plans.job(conn, ensure, job))
        return plan
    link = _link(conn, job) if current else None
    if link:
        schedule = _plans._schedule(conn, job + " calendar")
        if (not schedule or link["schedule_id"] != schedule["schedule_id"]
                or schedule["owner_sid"] != current["owner_sid"]):
            raise ValueError("Foreign trigger")
    _plans._text(database, "database")
    db = _plans._one(conn, """
        SELECT recovery_model_desc AS recovery FROM sys.databases
        WHERE name = ? AND state = 0 AND database_id > 4 AND source_database_id IS NULL
    """, database)
    if not db or not isinstance(enabled, bool):
        raise ValueError("Expected an online user database and boolean enabled")
    command = _command(database, destination, backup_type, copy_only, db["recovery"], instance_name)
    _merge(plan, "job", _plans.job(conn, ensure, job, enabled=enabled, description=marker))
    _merge(plan, "step", _plans.step(conn, ensure, job, _STEP, command=command,
                                    database_name="master", on_success_action=1,
                                    on_fail_action=2, retry_attempts=0))
    return plan


def _calendar(conn, ensure, name, fields):
    job, _, current = _owned(conn, name)
    target = job + " calendar"
    row = _plans._schedule(conn, target)
    link = _link(conn, job) if current else None
    plan = _plans.Plan(None)
    if link and (not row or link["schedule_id"] != row["schedule_id"]):
        raise ValueError("Unexpected job attachment")
    if ensure == "absent":
        if link:
            _merge(plan, "attachment", _plans.attachment(conn, ensure, target, job))
            if row["job_count"] == 1:
                plan.changes["schedule"] = {"exists": {"old": True, "new": False}}
                plan.call("dbo.sp_delete_schedule", schedule_id=row["schedule_id"], force_delete=0)
        return plan
    if row and (not link or row["owner_sid"] != current["owner_sid"]):
        raise ValueError("Foreign schedule")
    _merge(plan, "schedule", _plans.schedule(conn, ensure, target, **fields))
    _merge(plan, "attachment", _plans.attachment(conn, ensure, target, job))
    if not current:
        plan.pending = "Create the backup policy first"
    return plan


def _run(planner, instance, ensure, confirm, test, **options):
    if (ensure not in ("present", "absent") or not isinstance(test, bool)
            or (not test and confirm is not True)):
        return {"result": False, "error": "Use present/absent and test=True or confirm=True"}
    try:
        connection = connect(instance, __pillar__, 10, "msdb")
    except Exception:
        return {"result": False, "error": "Unsupported or unavailable SQL Server Agent connection"}
    try:
        with closing(connection) as conn:
            try:
                caps = _agent._capabilities(conn)
                service = _plans._one(conn, """
                    SELECT COUNT(*) AS running FROM sys.dm_server_services
                    WHERE servicename = N'SQL Server Agent (' + ? + N')' AND status = 4
                """, instance)
                if caps["agent_xps"] != 1 or service["running"] != 1:
                    raise RuntimeError("Agent unavailable")
            except Exception:
                return {"result": False, "error": "Unsupported or unavailable SQL Server Agent"}
            if not test:
                conn.autocommit = False
            plan = planner(conn, ensure, **options)
            if not plan.changes:
                return {"result": True, "changes": {}, "comment": "Already converged"}
            for proc, _ in plan.calls:
                _agent._check_write(conn, proc, caps)
            if test:
                return {"result": None, "changes": plan.changes,
                        "comment": plan.pending or "Would change backup configuration"}
            if plan.pending:
                return {"result": False, "error": plan.pending}
            _agent._apply_plan(conn, plan, planner, ensure, options)
            return {"result": True, "changes": plan.changes, "comment": "Backup configuration verified"}
    except Exception:
        return {"result": False, "error": "Backup configuration rejected; check ownership, database, target and permissions"}


def manage(name, database=None, destination=None, backup_type="full", copy_only=False,
           enabled=False, instance_name="MSSQLSERVER", ensure="present", confirm=False, test=False):
    """
    Return a preview or verified job/step changes, never the command. No job is run.
    Specify a local or native S3 prefix. Changes require confirm=True.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_backup_policy.manage name=night database=App destination='D:\\db' test=True
    """
    return _run(_policy, instance_name, ensure, confirm, test, name=name, database=database,
                destination=destination, backup_type=backup_type, copy_only=copy_only,
                enabled=enabled, instance_name=instance_name)


def manage_schedule(name, frequency=None, start_time=None, enabled=True, every=None,
                    weekdays=None, start_date=None, day=None, occurrence=None, subday=None,
                    subday_interval=None, end_time=None, instance_name="MSSQLSERVER",
                    ensure="present", confirm=False, test=False):
    """
    Return planned or verified calendar changes for an owned policy. Never update
    a shared schedule. Changes require confirm=True.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_backup_policy.manage_schedule name=night frequency=daily start_time=02:00:00 test=True
    """
    fields = dict(frequency=frequency, start_time=start_time, enabled=enabled, every=every,
                  weekdays=weekdays, start_date=start_date, day=day, occurrence=occurrence,
                  subday=subday, subday_interval=subday_interval, end_time=end_time)
    return _run(_calendar, instance_name, ensure, confirm, test, name=name, fields=fields)
