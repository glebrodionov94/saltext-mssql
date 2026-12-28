"""Transactional SQL Agent policies for native backups. Never start a job."""

import re
from contextlib import closing

from saltext.mssql.modules import win_mssql_agent_mod as _agent
from saltext.mssql.utils import _agent_plans as _plans
from saltext.mssql.utils import _operation, _restore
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
        try:
            _restore._url(destination)
            _restore._url(destination + "-" + "0" * 36 + ".bak")
            _restore.s3_root("/".join(destination.split("/", 4)[:4]))
        except _restore.Refusal:
            raise ValueError("Require a credential-free SQL-native S3 prefix") from None
        caps = __salt__["win_mssql_backup.capabilities"](instance)
        if caps.get("result") is not True or caps.get("s3_backup_supported") is not True:
            raise ValueError("Native S3 unsupported")
        device = "URL"
        parts = destination.split("/")[3:]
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
_STEP_FIELDS = dict(database_name="master", on_success_action=1, on_fail_action=2, retry_attempts=0)


def _database_command(conn, database, destination, backup_type, copy_only, instance):
    _plans._text(database, "database")
    db = _plans._one(conn, """
        SELECT recovery_model_desc AS recovery FROM sys.databases
        WHERE name = ? AND state = 0 AND database_id > 4 AND source_database_id IS NULL
    """, database)
    if not db:
        raise ValueError("Expected an online user database")
    return _command(database, destination, backup_type, copy_only, db["recovery"], instance)


def _check_command(conn, step, instance):
    """Only schedule a step that round-trips through the v1 backup generator."""
    if any(step[key] != value for key, value in _STEP_FIELDS.items()):
        raise ValueError("Modified backup step")
    command = step["command"]
    # Extract candidates only. The exact comparison below also checks quoting,
    # the whole declaration, device, suffix, options and absence of extra SQL.
    declaration, _, backup = command.partition("\n")
    prefix = declaration.partition("'")[2].partition("-'")[0]
    operation, _, target = backup.partition(" [")
    database, _, options = target.rpartition("] TO ")
    kind = "log" if operation == "BACKUP LOG" else "full"
    if options.endswith(", DIFFERENTIAL;"):
        kind = "differential"
    expected = _database_command(
        conn, database.replace("]]", "]"), prefix, kind, options.endswith(", COPY_ONLY;"), instance
    )
    if command != expected:
        raise ValueError("Modified backup command")
    return dict(database=database.replace("]]", "]"), destination=prefix, backup_type=kind,
                copy_only=options.endswith(", COPY_ONLY;"))


def _owned(conn, name):
    _plans._text(name, "policy", 90)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError("Invalid policy name")
    job = "Salt backup: " + name
    marker = "saltext.mssql.backup/v1:" + name
    current = _plans._job(conn, job)
    step = None
    if current:
        if (current["name"] != job or current["description"] != marker
                or current["start_step_id"] != 1):
            raise ValueError("Foreign or modified job")
        # sp_add_job defaults to the current login. A description alone is not
        # authority to change a job running under a different security context.
        caller = _plans._one(conn, """
            SELECT SUSER_SID() AS owner_sid, j.delete_level,
                   CASE WHEN EXISTS (SELECT 1 FROM dbo.sysalerts a WITH (HOLDLOCK)
                                     WHERE a.job_id = j.job_id)
                        THEN 1 ELSE 0 END AS alert_trigger
            FROM dbo.sysjobs j WITH (HOLDLOCK)
            WHERE j.name = ? AND j.owner_sid = SUSER_SID()
        """, job)
        if not caller or not caller["owner_sid"] or caller["owner_sid"] != current["owner_sid"]:
            raise ValueError("Foreign job owner")
        if caller.get("delete_level", 0) != 0 or caller.get("alert_trigger", 0) != 0:
            raise ValueError("Self-deleting or alert-linked backup job")
        # _one rejects extra steps. Never adopt another step or execution identity.
        step = _plans._one(conn, """
            SELECT s.step_id, s.step_name, s.subsystem, s.database_user_name,
                   s.output_file_name, s.flags, s.proxy_id, s.command, s.database_name,
                   s.on_success_action, s.on_fail_action, s.retry_attempts
            FROM dbo.sysjobsteps s WITH (HOLDLOCK)
            JOIN dbo.sysjobs j ON j.job_id = s.job_id WHERE j.name = ?
        """, job)
        if (
            not step or step["step_id"] != 1 or step["step_name"] != _STEP
            or step["subsystem"] != "TSQL" or step.get("database_user_name")
            or step.get("output_file_name") or step.get("flags", 0) != 0
            or step.get("proxy_id") not in (None, 0)
        ):
            raise ValueError("Foreign step")
    return job, marker, current, step


def _calendar_settings(row):
    """Decode only reproducible Agent values; reject unknown codes or mask bits."""
    def clock(value):
        raw = f"{value:06d}"
        return f"{raw[:2]}:{raw[2:4]}:{raw[4:]}"

    kind = {1: "once", 4: "daily", 8: "weekly", 16: "monthly", 32: "monthly_relative"}[row["freq_type"]]
    fields = dict(frequency=kind, start_time=clock(row["active_start_time"]),
                  every=None, weekdays=None, start_date=None, day=None, occurrence=None,
                  subday=None, subday_interval=None, end_time=None)
    if "active_start_date" in row:
        date = f"{row['active_start_date']:08d}"
        fields["start_date"] = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    interval = row["freq_interval"]
    if kind != "once":
        fields["every"] = interval if kind == "daily" else row["freq_recurrence_factor"]
        if "active_end_time" in row:
            fields["end_time"] = clock(row["active_end_time"])
    if kind == "weekly":
        fields["weekdays"] = [day for day, bit in _plans._DAYS.items() if interval & bit]
    elif kind == "monthly":
        fields["day"] = interval
    elif kind == "monthly_relative":
        fields["day"] = {v: k for k, v in _plans._RELATIVE_DAYS.items()}[interval]
        fields["occurrence"] = {v: k for k, v in _plans._OCCURRENCES.items()}[row["freq_relative_interval"]]
    unit = row["freq_subday_type"]
    if unit != 1:
        fields["subday"] = {v[0]: k for k, v in _plans._SUBDAY.items()}[unit]
        fields["subday_interval"] = row["freq_subday_interval"]
    encoded = _plans._frequency(**fields)
    if (type(row["enabled"]) is not bool
            or any(type(row[k]) is not int or row[k] != value for k, value in encoded.items())):
        raise ValueError("Unrepresentable schedule")
    return dict(enabled=row["enabled"], **{k: v for k, v in fields.items() if v is not None})


def info(name, instance_name="MSSQLSERVER"):
    """Read an owned backup policy and its private calendar without exposing SQL.

    Reuse settings with manage and relationships.schedule.settings with manage_schedule.
    Missing policy returns exists=False. Foreign or modified steps fail closed.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_backup_policy.info name=night
    """
    try:
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            _agent._capabilities(conn)
            job, _, current, step = _owned(conn, name)
            if not current:
                return dict(result=True, exists=False, item=None)
            if current["local_target"] != 1 or type(current["enabled"]) is not bool:
                raise ValueError("Invalid local job")
            settings = _check_command(conn, step, instance_name)
            settings["enabled"] = current["enabled"]
            calendar = None
            link = _link(conn, job)
            if link:
                row = _plans._schedule(conn, job + " calendar")
                _check_link(link, row, current)
                calendar = dict(id={"name": name}, scope={"instance_name": instance_name},
                                settings=_calendar_settings(row), state={"attached": True})
            item = dict(id={"name": name}, scope={"instance_name": instance_name},
                        settings=settings, state={"local_target": True}, relationships={"schedule": calendar})
            return dict(result=True, exists=True, item=item)
    except Exception:
        return dict(result=False, error="Cannot verify owned backup policy and calendar")


def _merge(plan, key, part):
    if part.changes:
        plan.changes[key] = part.changes
        plan.calls.extend(part.calls)


def _link(conn, job):
    return _plans._one(conn, """
        SELECT x.schedule_id FROM dbo.sysjobschedules x WITH (HOLDLOCK)
        JOIN dbo.sysjobs j ON j.job_id = x.job_id WHERE j.name = ?
    """, job)


def _check_link(link, schedule, current, *, detaching=False):
    if not link:
        return
    if (
        not schedule or link["schedule_id"] != schedule["schedule_id"]
        or schedule.get("name", schedule.get("schedule_name")) != current["name"] + " calendar"
        or schedule["owner_sid"] != current["owner_sid"]
    ):
        raise ValueError("Foreign trigger")
    _plans._number(schedule["job_count"], "job_count", 1)
    if schedule["job_count"] != 1 and not detaching:
        raise ValueError("Shared backup calendar")


def _policy(conn, ensure, name, fields, instance_name):
    job, marker, current, step = _owned(conn, name)
    plan = _plans.Plan(None)
    if ensure == "absent":
        if current and _link(conn, job):
            raise ValueError("Remove schedule first")
        _merge(plan, "job", _plans.job(conn, ensure, job))
        return plan
    link = _link(conn, job) if current else None
    if link:
        schedule = _plans._schedule(conn, job + " calendar")
        _check_link(link, schedule, current)
    database, destination = fields["database"], fields["destination"]
    enabled = fields.get("enabled", current["enabled"] if current else False)
    defaults = dict(backup_type="full", copy_only=False)
    if step and not defaults.keys() <= fields.keys():
        defaults = _check_command(conn, step, instance_name)
    backup_type = fields.get("backup_type", defaults["backup_type"])
    copy_only = fields.get("copy_only", defaults["copy_only"])
    # Pin resolved defaults in our private settings copy for verification.
    fields.update(enabled=enabled, backup_type=backup_type, copy_only=copy_only)
    if not isinstance(enabled, bool):
        raise ValueError("Expected boolean enabled")
    command = _database_command(conn, database, destination, backup_type, copy_only, instance_name)
    _merge(plan, "job", _plans.job(conn, ensure, job, enabled=enabled, description=marker))
    _merge(plan, "step", _plans.step(conn, ensure, job, _STEP, command=command,
                                    **_STEP_FIELDS))
    if "command" in plan.changes.get("step", {}):
        del plan.changes["step"]["command"]
        plan.changes["step"]["action"] = "replace_command" if step else "create_command"
        try:
            old = _check_command(conn, step, instance_name) if step else {}
        except ValueError:
            # Keep the opaque command change for modified or unrecognized SQL.
            return plan
        for key, value in dict(database=database, destination=destination,
                               backup_type=backup_type, copy_only=copy_only).items():
            if old.get(key) != value:
                plan.changes["step"][key] = dict(old=old.get(key), new=value)
    return plan


def _calendar(conn, ensure, name, fields, instance_name, before_detach=None):
    job, _, current, step = _owned(conn, name)
    if current and ensure == "present":
        _check_command(conn, step, instance_name)
    target = job + " calendar"
    row = _plans._schedule(conn, target)
    if before_detach is not None:
        remaining = before_detach["job_count"] - 1
        expected = dict(before_detach, job_count=remaining) if remaining else None
        if not current or row != expected:
            raise RuntimeError("Calendar removal verification failed")
    link = _link(conn, job) if current else None
    plan = _plans.Plan(row)
    _check_link(link, row, current, detaching=ensure == "absent")
    if ensure == "absent":
        if link:
            _merge(plan, "attachment", _plans.attachment(conn, ensure, target, job))
            if row["job_count"] == 1:
                plan.changes["schedule"] = {"exists": {"old": True, "new": False}}
                plan.call("dbo.sp_delete_schedule", schedule_id=row["schedule_id"], force_delete=0)
        return plan
    if row and not link:
        raise ValueError("Foreign schedule")
    fields.setdefault("enabled", row["enabled"] if row else True)
    if type(fields["enabled"]) is not bool:
        raise ValueError("Expected boolean enabled")
    schedule = _plans.schedule(conn, ensure, target, **fields)
    if schedule.changes:
        # Project the exact planned SQL fields, not the original spelling or
        # order of weekdays. Preserve catalog defaults that will not be written.
        original = _calendar_settings(schedule.current) if schedule.current else {}
        proposed = dict(schedule.current or {})
        proposed.update({k: v["new"] for k, v in schedule.changes.items() if k != "exists"})
        desired = _calendar_settings(proposed)
        delta = {k: {"old": original.get(k), "new": desired.get(k)}
                 for k in sorted(original.keys() | desired.keys()) if original.get(k) != desired.get(k)}
        if "exists" in schedule.changes:
            delta["exists"] = schedule.changes["exists"]
        if not delta:
            raise ValueError("Unrepresentable schedule change")
        schedule.changes = delta
    _merge(plan, "schedule", schedule)
    _merge(plan, "attachment", _plans.attachment(conn, ensure, target, job))
    if not current:
        plan.pending = "Create the backup policy first"
    return plan


def _apply(conn, plan, planner, ensure, options):
    phase = "statement"
    try:
        for proc, params in plan.calls:
            _agent._execute(conn, proc, params)
        phase = "verification"
        after = planner(conn, ensure, **options)
        if after.changes or after.pending or plan.attachment_schedule_id != after.attachment_schedule_id:
            raise RuntimeError("Backup verification failed")
        phase = "commit"
        conn.commit()
    except Exception:
        failed = phase
        try:
            conn.rollback()
        except Exception:
            phase = "rollback"
        unknown = phase in ("commit", "rollback")
        return _operation.outcome(
            "uncertain" if unknown else "failed",
            "Backup transaction uncertain; inspect catalog before retry" if unknown
            else "Backup transaction failed and rolled back",
            stage=phase, phase=phase, failed_phase=failed, committed=False, outcome_unknown=unknown,
        )
    return _operation.outcome("applied", "Backup configuration verified", plan.changes,
                              phase="commit", committed=True, outcome_unknown=False)


def _run(planner, instance, ensure, confirm, test, **options):
    if (ensure not in ("present", "absent") or type(test) is not bool or type(confirm) is not bool
            or (not test and confirm is not True)):
        return _invalid()
    try:
        connection = connect(instance, __pillar__, 10, "msdb")
    except Exception:
        return _operation.outcome("failed", "Unsupported or unavailable SQL Server Agent connection", stage="connect", code="connection_failed")
    outcome = None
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
                return _operation.outcome("failed", "Unsupported or unavailable SQL Server Agent", stage="preflight", code="agent_unavailable")
            if not test:
                conn.autocommit = False
            plan = planner(conn, ensure, **options)
            if not plan.changes:
                return _operation.outcome("noop", "Already converged")
            for proc, _ in plan.calls:
                _agent._check_write(conn, proc, caps)
            if test:
                return _operation.outcome("planned", plan.pending or "Would change backup configuration",
                                          plan.changes, parent_missing=bool(plan.pending))
            if plan.pending:
                return _operation.outcome("failed", plan.pending, parent_missing=True,
                                          stage="plan", code="parent_missing")
            # Verify private deletion or shared preservation, not just detachment.
            if planner is _calendar and ensure == "absent":
                options["before_detach"] = plan.current
            outcome = _apply(conn, plan, planner, ensure, options)
            return outcome
    except Exception:
        if outcome is not None:
            if outcome["committed"]:
                return _operation.outcome(
                    "partial", "Backup configuration committed but connection cleanup failed",
                    outcome["changes"], phase="close", committed=True, outcome_unknown=False,
                    stage="close", code="cleanup_failed",
                )
            return dict(outcome, cleanup_failed=True)
        return _operation.outcome(
            "failed", "Backup configuration rejected; check ownership, database, target and permissions",
            phase="plan", stage="plan", code="plan_rejected", committed=False, outcome_unknown=False,
        )


def _invalid():
    return _operation.outcome("failed", "Check policy name, settings, ensure and test or confirm flags",
                              stage="input", code="invalid_request")


def _settings(name, settings, ensure, allowed):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,90}", name):
        raise ValueError
    if ensure == "absent" and settings is None:
        return {}
    if (ensure != "present" or not isinstance(settings, dict) or not settings
            or settings.keys() - allowed or any(v is None for v in settings.values())
            or type(settings.get("enabled", False)) is not bool):
        raise ValueError
    return settings.copy()


def manage(name, settings=None, instance_name="MSSQLSERVER", ensure="present", confirm=False, test=False):
    """Return a planned, noop or committed job/step outcome without running a job.

    Supply database and destination prefix. Omit settings for absent. Apply requires
    confirm=True. Inspect uncertain transactions before retrying.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_backup_policy.manage name=night settings='{database: App, destination: D:\\db}' test=True
    """
    try:
        fields = _settings(name, settings, ensure,
                           {"database", "destination", "backup_type", "copy_only", "enabled"})
        if ensure == "present":
            _plans._text(fields["database"], "database")
            _plans._text(fields["destination"], "destination", 218)
            if (type(fields.get("copy_only", False)) is not bool
                    or fields.get("backup_type", "full") not in ("full", "log", "differential")):
                raise ValueError
    except (ValueError, KeyError):
        return _invalid()
    return _run(_policy, instance_name, ensure, confirm, test, name=name, fields=fields,
                instance_name=instance_name)


def manage_schedule(name, settings=None, instance_name="MSSQLSERVER", ensure="present",
                    confirm=False, test=False):
    """Return planned or verified changes for an owned private calendar.

    Supply frequency and start_time with recurrence options. Omit settings for
    absent. Apply requires confirm=True. A missing policy sets parent_missing.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_backup_policy.manage_schedule name=night settings='{frequency: daily, start_time: "02:00:00"}' test=True
    """
    try:
        keys = {"frequency", "start_time", "every", "weekdays", "start_date", "day",
                "occurrence", "subday", "subday_interval", "end_time"}
        fields = _settings(name, settings, ensure, keys | {"enabled"})
        if ensure == "present":
            _plans._frequency(**{k: fields.get(k) for k in keys})
    except (TypeError, ValueError):
        return _invalid()
    return _run(_calendar, instance_name, ensure, confirm, test, name=name, fields=fields,
                instance_name=instance_name)
