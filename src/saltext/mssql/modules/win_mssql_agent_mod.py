"""Manage local SQL Server Agent notifications, jobs, T-SQL steps and schedules."""

from contextlib import closing
from datetime import datetime as _datetime

from saltext.mssql.utils import _agent_plans as _plans
from saltext.mssql.utils._agent_plans import _text
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._odbc import ODBCError
from saltext.mssql.utils._platform import is_windows
from saltext.mssql.utils._sql import execute_query

__virtualname__ = "win_mssql_agent"

_CAPABILITIES = """
    SELECT CAST(SERVERPROPERTY('ProductMajorVersion') AS int) AS major,
           CAST(SERVERPROPERTY('EngineEdition') AS int) AS engine,
           (SELECT CAST(value_in_use AS int) FROM sys.configurations
            WHERE name = 'Agent XPs') AS agent_xps
"""
_READ = {
    "operator": """
        SELECT name, email_address, CAST(enabled AS bit) AS enabled
        FROM dbo.sysoperators WITH (HOLDLOCK) WHERE name = ?
    """,
    "alert": """
        SELECT name, ISNULL(message_id, 0) AS message_id, ISNULL(severity, 0) AS severity,
               CAST(enabled AS bit) AS enabled
        FROM dbo.sysalerts WITH (HOLDLOCK) WHERE name = ?
    """,
    "notification": """
        SELECT a.name AS alert_name, o.name AS operator_name, n.notification_method
        FROM dbo.sysalerts AS a WITH (HOLDLOCK)
        CROSS JOIN dbo.sysoperators AS o WITH (HOLDLOCK)
        LEFT JOIN dbo.sysnotifications AS n WITH (HOLDLOCK)
          ON n.alert_id = a.id AND n.operator_id = o.id
        WHERE a.name = ? AND o.name = ?
    """,
}


def __virtual__():
    if not is_windows():
        return False, "win_mssql_agent requires a Windows Minion"
    return __virtualname__


def _validate(kind, keys, ensure, fields):
    for key, value in keys.items():
        _text(value, key, 128)
    operator = keys["name"] if kind == "operator" else keys.get("operator_name", "")
    if "%" in operator:
        raise ValueError("Operator names cannot contain %")
    if ensure not in ("info", "present", "absent"):
        raise ValueError("ensure must be present or absent")
    if ensure != "present" and fields:
        raise ValueError("Only present accepts resource properties")
    if "enabled" in fields and not isinstance(fields["enabled"], bool):
        raise ValueError("enabled must be a boolean")
    if kind == "operator" and "email_address" in fields:
        _text(fields["email_address"], "email_address", 100)
    if kind == "alert" and ensure == "present":
        if ("severity" in fields) == ("message_id" in fields):
            raise ValueError("Specify exactly one of severity or message_id")
        for key, maximum in (("severity", 25), ("message_id", 2147483647)):
            if key not in fields:
                # Explicitly reset the old selector when switching alert type.
                fields[key] = 0
                continue
            value = fields[key]
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError(f"{key} must be an integer from 1 to {maximum}")


def _read(conn, kind, keys):
    rows = execute_query(conn, _READ[kind], tuple(keys.values()))["rows"]
    if len(rows) > 1:
        raise RuntimeError(f"Ambiguous SQL Agent {kind} lookup")
    return rows[0] if rows else None


def _plan(kind, current, ensure, fields):
    """Return the managed fields only. None denotes deletion, {} a possible bare create."""
    if kind == "notification":
        old_mask = (current or {}).get("notification_method") or 0
        new_mask = old_mask | 1 if ensure == "present" else old_mask & ~1
        return {"notification_method": new_mask} if new_mask else None
    if kind == "alert" and current and not (current["severity"] or current["message_id"]):
        raise ValueError("Only SQL Server message and severity alerts can be managed")
    return fields if ensure == "present" else None


def _exists(kind, row):
    return row is not None and (kind != "notification" or bool(row["notification_method"]))


def _diff(kind, current, desired):
    exists = _exists(kind, current)
    if desired is None:
        return {kind: {"old": current, "new": None}} if exists else {}
    if not exists:
        return {kind: {"old": None, "new": {"exists": True, **desired}}}
    return {
        key: {"old": current[key], "new": value}
        for key, value in desired.items()
        if current[key] != value
    }


def _check_write(conn, proc, caps):
    if caps["agent_xps"] != 1:
        raise RuntimeError("SQL Server Agent XPs must be enabled before changes")
    if proc == "master.dbo.sp_MSsetalertinfo":
        # The fail-safe planner already checked sysadmin and the master procedure.
        return
    row = execute_query(
        conn,
        """SELECT HAS_PERMS_BY_NAME(?, 'OBJECT', 'EXECUTE') AS can_execute,
                  IS_SRVROLEMEMBER('sysadmin') AS is_admin""",
        (proc,),
    )["rows"][0]
    if row["can_execute"] != 1:
        raise PermissionError(f"EXECUTE permission required on msdb.{proc}")
    if proc in ("dbo.sp_update_alert", "dbo.sp_update_notification", "dbo.sp_delete_notification"):
        if row["is_admin"] != 1:
            raise PermissionError(f"sysadmin required for msdb.{proc}")


def _execute(conn, proc, arguments):
    # Procedure and argument names come exclusively from internal constants.
    bindings = ", ".join(f"@{key} = ?" for key in arguments)
    sql = f"""
        SET NOCOUNT ON;
        DECLARE @rc int;
        EXEC @rc = {proc} {bindings};
        IF ISNULL(@rc, 1) <> 0 THROW 50000, 'SQL Agent procedure failed', 1;
    """
    with closing(conn.cursor()) as cursor:
        cursor.execute(sql, tuple(arguments.values()))
        # ODBC can deliver an error after the initial result.
        while cursor.nextset():
            pass


def _rollback(conn, primary, phase):
    try:
        conn.rollback()
    except Exception:
        # Re-raise the original ODBC error so close still recognizes its session.
        if isinstance(primary, ODBCError):
            primary.rollback_uncertain = True
        else:
            message = f"SQL Agent {phase} failed; rollback outcome uncertain"
            raise _RollbackUncertain(message) from None


class _RollbackUncertain(RuntimeError):
    """Safe fallback for a non-ODBC failure during a transaction."""


def _failure(exc, step=False):
    if isinstance(exc, ODBCError) and getattr(exc, "rollback_uncertain", False):
        category = exc.classification or (exc.args[0] if len(exc.args) == 2 else None)
        detail = f" ({category})" if category else ""
        message = f"{exc}{detail}; rollback outcome uncertain"
    elif step and type(exc) not in (ValueError, PermissionError, _RollbackUncertain):
        # A driver error may echo a statement or parameter, including a step command.
        message = "SQL Agent step operation failed"
    else:
        message = str(exc)
    return {"result": False, "changes": {}, "error": message}


def _capabilities(conn):
    caps = execute_query(conn, _CAPABILITIES)["rows"][0]
    if (caps["major"] or 0) < 11 or caps["engine"] not in (2, 3):
        raise RuntimeError("Requires SQL Server 2012+ with Agent support (no Express)")
    return caps


def _run(kind, keys, instance_name, ensure="info", *, confirm=False, test=False, **options):
    try:
        fields = {key: value for key, value in options.items() if value is not None}
        _validate(kind, keys, ensure, fields)
        if not isinstance(test, bool):
            raise ValueError("test must be a boolean")
        if ensure != "info" and not test and confirm is not True:
            raise ValueError("Changing SQL Server Agent requires confirm=True")
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            caps = _capabilities(conn)
            if not test and ensure != "info":
                # Preserve the resolved names and notification bits through verification.
                conn.autocommit = False
            current = _read(conn, kind, keys)
            exists = _exists(kind, current)
            if ensure == "info":
                return {"result": True, "exists": exists, kind: current if exists else None}
            desired = _plan(kind, current, ensure, fields)
            changes = _diff(kind, current, desired)
            if not changes:
                return {"result": True, "changes": {}, "comment": f"No {kind} changes required"}
            if kind == "notification" and current is None and not test:
                raise ValueError("The SQL Agent alert and operator must both exist")
            action = "update" if exists else "add"
            if desired is None:
                action = "delete"
            proc = f"dbo.sp_{action}_{kind}"
            _check_write(conn, proc, caps)
            if test:
                comment = f"Would {action} {kind}"
                if kind == "notification" and current is None:
                    comment += " once both the alert and operator exist"
                return {"result": None, "changes": changes, "comment": comment}
            phase = "statement"
            try:
                _execute(conn, proc, {**keys, **(desired or {})})
                phase = "verification"
                if _diff(kind, _read(conn, kind, keys), desired):
                    raise RuntimeError(f"SQL Agent {kind} verification failed after {action}")
                phase = "commit"
                conn.commit()
            except Exception as exc:
                _rollback(conn, exc, phase)
                raise
            return {"result": True, "changes": changes, "comment": f"Applied {kind} {action}"}
    except Exception as exc:  # Salt execution modules return structured failures.
        return _failure(exc)


def operator_info(name, instance_name="MSSQLSERVER"):
    """
    Read a local SQL Agent operator.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.operator_info DBA
    """
    return _run("operator", {"name": name}, instance_name)


def manage_operator(
    name,
    instance_name="MSSQLSERVER",
    ensure="present",
    email_address=None,
    enabled=None,
    confirm=False,
    test=False,
):
    """
    Create, update or delete an operator. Omitted properties are preserved.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.manage_operator DBA email_address=dba@example.org test=True
    """
    return _run(
        "operator",
        {"name": name},
        instance_name,
        ensure,
        email_address=email_address,
        enabled=enabled,
        confirm=confirm,
        test=test,
    )


def alert_info(name, instance_name="MSSQLSERVER"):
    """
    Read a local SQL Agent alert.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.alert_info IO825
    """
    return _run("alert", {"name": name}, instance_name)


def manage_alert(
    name,
    instance_name="MSSQLSERVER",
    ensure="present",
    severity=None,
    message_id=None,
    enabled=None,
    confirm=False,
    test=False,
):
    """
    Manage an event alert by severity or message ID. Use neither when deleting.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.manage_alert IO825 message_id=825 test=True
    """
    return _run(
        "alert",
        {"name": name},
        instance_name,
        ensure,
        severity=severity,
        message_id=message_id,
        enabled=enabled,
        confirm=confirm,
        test=test,
    )


def notification_info(alert_name, operator_name, instance_name="MSSQLSERVER"):
    """
    Read the notification method bitmask for one alert and operator.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.notification_info IO825 DBA
    """
    keys = {"alert_name": alert_name, "operator_name": operator_name}
    return _run("notification", keys, instance_name)


def manage_email_notification(
    alert_name,
    operator_name,
    instance_name="MSSQLSERVER",
    ensure="present",
    confirm=False,
    test=False,
):
    """
    Manage only the email bit of an alert subscription. Preserve pager and net send.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.manage_email_notification IO825 DBA test=True
    """
    keys = {"alert_name": alert_name, "operator_name": operator_name}
    return _run("notification", keys, instance_name, ensure, confirm=confirm, test=test)


def _apply_plan(conn, plan, planner, ensure, options):
    # Job creation and local targeting must commit together. Registry changes
    # (fail-safe configuration) do not participate in SQL transactions.
    transactional = planner is not _plans.failsafe
    phase = "statement"
    try:
        for proc, params in plan.calls:
            _execute(conn, proc, params)
        if planner is _plans.job and plan.current is None and ensure == "present":
            # The create-only default becomes unmanaged on a later invocation,
            # but must still be verified before committing this transaction.
            options = {**options, "enabled": plan.changes["enabled"]["new"]}
        phase = "verification"
        after = planner(conn, ensure, **options)
        # A missing link alone cannot prove detach retained both endpoints.
        if (
            after.changes
            or after.pending
            or plan.attachment_schedule_id != after.attachment_schedule_id
        ):
            raise RuntimeError("SQL Agent post-write verification failed")
        if transactional:
            phase = "commit"
            conn.commit()
    except Exception as exc:
        if transactional:
            _rollback(conn, exc, phase)
        raise


def _resource(planner, instance_name, ensure, confirm=False, test=False, **options):
    kind = planner.__name__
    try:
        if ensure not in ("info", "present", "absent"):
            raise ValueError("ensure must be present or absent")
        if not isinstance(test, bool):
            raise ValueError("test must be a boolean")
        if ensure != "info" and not test and confirm is not True:
            raise ValueError("Changing SQL Server Agent requires confirm=True")
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            caps = _capabilities(conn)
            if not test and ensure != "info" and planner is not _plans.failsafe:
                # Keep the catalog locks until verification. Deleting a step
                # can otherwise renumber the ID we just resolved by name.
                conn.autocommit = False
            plan = planner(conn, ensure, **options)
            if ensure == "info":
                return {"result": True, "exists": plan.current is not None, kind: plan.current}
            if plan.pending and not test:
                raise ValueError(plan.pending)
            if not plan.changes and not plan.pending:
                return {"result": True, "changes": {}, "comment": f"No {kind} changes required"}
            for proc, _ in plan.calls:
                _check_write(conn, proc, caps)
            if test:
                return {
                    "result": None,
                    "changes": plan.changes,
                    "comment": plan.pending or f"Would update SQL Agent {kind}",
                }
            _apply_plan(conn, plan, planner, ensure, options)
            return {"result": True, "changes": plan.changes, "comment": f"Updated SQL Agent {kind}"}
    except Exception as exc:
        return _failure(exc, step=planner is _plans.step)


def failsafe_info(instance_name="MSSQLSERVER"):
    """
    Read the instance-wide fail-safe assignment and notification mask.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.failsafe_info
    """
    return _resource(
        _plans.failsafe,
        instance_name,
        "info",
    )


def manage_failsafe(
    name,
    instance_name="MSSQLSERVER",
    ensure="present",
    notification_method=None,
    allow_replace=False,
    confirm=False,
    test=False,
):
    """
    Manage the named fail-safe assignment. Replacement requires allow_replace=True.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.manage_failsafe DBA notification_method=NotifyEmail test=True
    """
    return _resource(
        _plans.failsafe,
        instance_name,
        ensure,
        confirm,
        test,
        name=name,
        notification_method=notification_method,
        allow_replace=allow_replace,
    )


def job_info(name, instance_name="MSSQLSERVER"):
    """
    Inspect a local job and its target.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.job_info Maintenance
    """
    return _resource(
        _plans.job,
        instance_name,
        "info",
        name=name,
    )


def manage_job(
    name,
    instance_name="MSSQLSERVER",
    ensure="present",
    enabled=None,
    description=None,
    confirm=False,
    test=False,
):
    """
    Manage a local job. New jobs default to disabled.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.manage_job Maintenance enabled=False test=True
    """
    return _resource(
        _plans.job,
        instance_name,
        ensure,
        confirm,
        test,
        name=name,
        enabled=enabled,
        description=description,
    )


def step_info(name, job_name, instance_name="MSSQLSERVER"):
    """
    Read step metadata without disclosing the command.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.step_info Check Maintenance
    """
    return _resource(
        _plans.step,
        instance_name,
        "info",
        name=name,
        job_name=job_name,
    )


def manage_step(
    name,
    job_name,
    instance_name="MSSQLSERVER",
    ensure="present",
    command=None,
    database_name=None,
    retry_attempts=None,
    retry_interval=None,
    on_success_action=None,
    on_fail_action=None,
    confirm=False,
    test=False,
):
    """
    Manage a named T-SQL step. New steps are appended to the job.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.manage_step Check Maintenance command="SELECT 1" test=True
    """
    return _resource(
        _plans.step,
        instance_name,
        ensure,
        confirm,
        test,
        name=name,
        job_name=job_name,
        command=command,
        database_name=database_name,
        retry_attempts=retry_attempts,
        retry_interval=retry_interval,
        on_success_action=on_success_action,
        on_fail_action=on_fail_action,
    )


def schedule_info(name, instance_name="MSSQLSERVER"):
    """
    Read a named schedule and its job count.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.schedule_info Nightly
    """
    return _resource(
        _plans.schedule,
        instance_name,
        "info",
        name=name,
    )


def manage_schedule(
    name,
    instance_name="MSSQLSERVER",
    ensure="present",
    frequency=None,
    start_time=None,
    every=None,
    weekdays=None,
    enabled=None,
    allow_shared_update=False,
    confirm=False,
    test=False,
    start_date=None,
    day=None,
    occurrence=None,
    subday=None,
    subday_interval=None,
    end_time=None,
):
    """
    Return a schedule plan (test=True) or verified changes (confirm=True).

    Use once with start_date, daily, weekly with weekdays, monthly with day,
    or monthly_relative with day and occurrence. Times are local HH:MM:SS.
    Recurring schedules accept subday and subday_interval. Shared updates
    require allow_shared_update=True.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.manage_schedule Nightly frequency=daily start_time=01:00:00 test=True
    """
    return _resource(
        _plans.schedule,
        instance_name,
        ensure,
        confirm,
        test,
        name=name,
        frequency=frequency,
        start_time=start_time,
        every=every,
        weekdays=weekdays,
        enabled=enabled,
        allow_shared_update=allow_shared_update,
        start_date=start_date,
        day=day,
        occurrence=occurrence,
        subday=subday,
        subday_interval=subday_interval,
        end_time=end_time,
    )


def attachment_info(name, job_name, instance_name="MSSQLSERVER"):
    """
    Check whether a named schedule is attached to a job.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.attachment_info Nightly Maintenance
    """
    return _resource(
        _plans.attachment,
        instance_name,
        "info",
        name=name,
        job_name=job_name,
    )


def manage_attachment(
    name,
    job_name,
    instance_name="MSSQLSERVER",
    ensure="present",
    confirm=False,
    test=False,
):
    """
    Attach an existing schedule to one local job.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.manage_attachment Nightly Maintenance test=True
    """
    return _resource(
        _plans.attachment,
        instance_name,
        ensure,
        confirm,
        test,
        name=name,
        job_name=job_name,
    )


def job_history(
    server_timezone, instance_name="MSSQLSERVER", job_name=None, since=None, until=None,
    limit=100, before_id=None,
):
    """
    Return newest job summaries and step attempts with an exclusive next_before_id.

    Requires SQL Server 2016+ and the Windows time zone used by Agent. Filter
    UTC starts with inclusive since and exclusive until (YYYY-MM-DDTHH:MM:SSZ).
    Pages contain at most 500 entries. No command or message text is returned.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.job_history server_timezone=UTC job_name=Inventory limit=25
    """
    try:
        _text(server_timezone, "server_timezone")
        _plans._number(limit, "limit", 1, 500)
        conditions = ["h.run_date > 0"]
        params = [limit + 1, server_timezone]
        if job_name is not None:
            _text(job_name, "job_name")
            conditions.append("j.name = ?")
            params.append(job_name)
        if before_id is not None:
            _plans._number(before_id, "before_id", 1)
            conditions.append("h.instance_id < ?")
            params.append(before_id)
        for value, operator in ((since, ">="), (until, "<")):
            if value is not None:
                _text(value, "UTC timestamp", 20)
                if len(value) != 20:
                    raise ValueError("Expected YYYY-MM-DDTHH:MM:SSZ")
                _datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
                conditions.append(f"u.started {operator} CONVERT(datetime2, ?, 126)")
                params.append(value[:-1])
        if since and until and since >= until:
            raise ValueError("since must precede until")
    except ValueError:
        return {"result": False, "error": "Invalid history filter, time zone or page bound"}

    # Agent stores wall-clock starts without an offset. Use historical zone
    # rules rather than applying the server's current offset to earlier runs.
    sql = f"""
        SELECT TOP (?) h.instance_id, j.name AS job_name, h.step_id, h.run_status,
               h.retries_attempted, h.run_duration,
               CONVERT(char(19), u.started, 126) + 'Z' AS started_utc
        FROM dbo.sysjobhistory h JOIN dbo.sysjobs j ON j.job_id = h.job_id
        CROSS APPLY (VALUES (DATEADD(second,
            h.run_time / 10000 * 3600 + h.run_time / 100 % 100 * 60 + h.run_time % 100,
            TRY_CONVERT(datetime2, CONVERT(char(8), h.run_date), 112)))) AS l(started)
        CROSS APPLY (VALUES (CAST(l.started AT TIME ZONE ? AT TIME ZONE 'UTC'
                                  AS datetime2))) AS u(started)
        WHERE {' AND '.join(conditions)}
        ORDER BY h.instance_id DESC
    """
    try:
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            caps = _capabilities(conn)
            if caps["major"] < 13 or not caps["agent_xps"]:
                return {"result": False, "error": "Requires SQL Server 2016+ and Agent XPs"}
            rows = execute_query(conn, sql, tuple(params))["rows"]
        outcomes = {0: "failed", 1: "succeeded", 2: "retry", 3: "canceled", 4: "in_progress"}
        history = []
        for row in rows[:limit]:
            duration = row["run_duration"]
            history.append({
                "instance_id": row["instance_id"],
                "job_name": row["job_name"],
                "step_id": row["step_id"],
                "kind": "step" if row["step_id"] else "job",
                "outcome": outcomes.get(row["run_status"], "unknown"),
                "retries_attempted": row["retries_attempted"],
                "duration_seconds": duration // 10000 * 3600 + duration // 100 % 100 * 60 + duration % 100,
                "started_utc": row["started_utc"],
            })
        cursor = history[-1]["instance_id"] if len(rows) > limit else None
        return {"result": True, "history": history, "next_before_id": cursor}
    except Exception:
        return {"result": False, "error": "Agent history unavailable; check access and time zone"}


def job_list(
    instance_name="MSSQLSERVER", include_steps=False, include_schedules=False,
    include_history=False, history_limit=5,
):
    """
    Return SQL Server Agent jobs keyed by lowercase job_id in ``jobs``.

    Requires SQL Server 2019+ with Agent support and SELECT on msdb.dbo.sysjobs.
    Agent does not need to be running. Requested lists are empty for jobs
    without matching rows; unrequested lists are omitted. Additional SELECT
    permissions in msdb are required on sysjobsteps, sysjobschedules and
    sysschedules, or sysjobhistory for the respective options. History contains
    the newest history_limit (1-500) job summaries per job, in descending
    instance_id order, with native Agent local date, time and duration integers.
    No step commands, output or history messages are returned.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.job_list instance_name=MSSQLSERVER include_steps=True
    """
    sections = {
        "steps": include_steps, "schedules": include_schedules, "history": include_history,
    }
    if not all(isinstance(flag, bool) for flag in sections.values()):
        return {"result": False, "error": "Agent inventory switches must be boolean"}
    try:
        _text(instance_name, "instance_name")
        _plans._number(history_limit, "history_limit", 1, 500)
    except ValueError:
        return {"result": False, "error": "Invalid instance_name or history_limit (1-500)"}
    try:
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            if _capabilities(conn)["major"] < 15:
                return {"result": False, "error": "Agent inventory requires SQL Server 2019+"}
            jobs = {}
            sql = "SELECT job_id, name, enabled, start_step_id FROM dbo.sysjobs ORDER BY job_id"
            for row in execute_query(conn, sql)["rows"]:
                key = row["job_id"].lower()
                if not key or key in jobs:
                    raise ValueError("Invalid job identity")
                jobs[key] = {
                    "job_id": key,
                    "name": row["name"],
                    "enabled": bool(row["enabled"]),
                    "start_step_id": row["start_step_id"],
                }
            for section, requested in sections.items():
                if requested:
                    _job_details(conn, jobs, section, history_limit)
        return {"result": True, "jobs": jobs}
    except Exception:
        return {"result": False, "error": "Agent inventory unavailable; check msdb SELECT permissions"}


_JOB_DETAILS = {
    "steps": (
        """SELECT job_id, step_id, step_name, subsystem, database_name
           FROM dbo.sysjobsteps ORDER BY job_id, step_id""",
        ("step_id", "step_name", "subsystem", "database_name"),
    ),
    "schedules": (
        """SELECT j.job_id, s.schedule_id, s.name, s.enabled, s.freq_type, s.freq_interval
           FROM dbo.sysjobschedules j
           JOIN dbo.sysschedules s ON s.schedule_id = j.schedule_id
           ORDER BY j.job_id, s.schedule_id""",
        ("schedule_id", "name", "enabled", "freq_type", "freq_interval"),
    ),
    "history": (
        """SELECT job_id, instance_id, run_status, run_date, run_time, run_duration
           FROM (
               SELECT job_id, instance_id, run_status, run_date, run_time, run_duration,
                      ROW_NUMBER() OVER (PARTITION BY job_id ORDER BY instance_id DESC) AS rn
               FROM dbo.sysjobhistory WHERE step_id = 0
           ) AS summaries
           WHERE rn <= ? ORDER BY job_id, instance_id DESC""",
        ("instance_id", "run_status", "run_date", "run_time", "run_duration"),
    ),
}


def _job_details(conn, jobs, section, limit):
    sql, fields = _JOB_DETAILS[section]
    params = (limit,) if section == "history" else ()
    for job in jobs.values():
        job[section] = []
    for row in execute_query(conn, sql, params)["rows"]:
        job = jobs[row["job_id"].lower()]
        detail = {field: row[field] for field in fields}
        if section == "schedules":
            detail["enabled"] = bool(detail["enabled"])
        job[section].append(detail)


def operator_list(instance_name="MSSQLSERVER"):
    """
    Return local SQL Agent operators in ``operators``, ordered by name and ID.

    Each entry has the same name, email_address and enabled fields as
    ``operator_info``. Requires SELECT on msdb.dbo.sysoperators and SQL Server
    2012+ with Agent support. Agent XPs need not be enabled. An empty list
    means the read succeeded; permission or query failures return result=False.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.operator_list instance_name=MSSQLSERVER
    """
    try:
        _text(instance_name, "instance_name", 16)
    except ValueError:
        return {"result": False, "error": "Invalid instance_name"}
    try:
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            _capabilities(conn)
            sql = """
                SELECT name, email_address, CAST(enabled AS bit) AS enabled
                FROM dbo.sysoperators ORDER BY name, id
            """
            operators = execute_query(conn, sql)["rows"]
        return {"result": True, "operators": operators}
    except Exception:
        return {
            "result": False,
            "error": "Agent operator inventory unavailable; check msdb SELECT permissions",
        }


def alert_list(instance_name="MSSQLSERVER"):
    """
    Return local SQL Agent alerts in ``alerts``, ordered by name and ID.

    Each entry has the ``alert_info`` fields: name, message_id, severity and
    enabled. Requires SQL Server 2012+ with Agent support and SELECT on
    msdb.dbo.sysalerts. An empty list means no rows; a failed read returns
    ``result=False`` without inventory. No message text or commands are read.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.alert_list instance_name=MSSQLSERVER
    """
    sql = """
        SELECT name, ISNULL(message_id, 0) AS message_id, ISNULL(severity, 0) AS severity,
               CAST(enabled AS bit) AS enabled
        FROM dbo.sysalerts ORDER BY name, id
    """
    try:
        _text(instance_name, "instance_name", 16)
    except ValueError:
        return {"result": False, "error": "Invalid instance_name"}
    try:
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            _capabilities(conn)
            fields = ("name", "message_id", "severity", "enabled")
            alerts = [
                {field: row[field] for field in fields}
                for row in execute_query(conn, sql)["rows"]
            ]
        return {"result": True, "alerts": alerts}
    except Exception:
        return {"result": False, "error": "Cannot read Agent alerts; check msdb SELECT permissions"}


def job_status(name, instance_name="MSSQLSERVER"):
    """
    Return local job activity for the current Agent session only.

    Result indicates a successful read, not successful job execution. Status is
    idle, queued, running, succeeded, failed, canceled or unknown. Times are
    server local. Requires msdb catalog and sys.dm_server_services visibility.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.job_status name=Inventory
    """
    from saltext.mssql.utils import _job_status

    return _job_status.status(name, instance_name, __pillar__, connect, execute_query)


def wait_job(name, instance_name="MSSQLSERVER", timeout=300, interval=2, run_id=None):
    """
    Follow an active local job, or supply the run_id from start_job to include
    a fast completion or a pending manual request. Only a new linked successful
    summary returns result=True. This never starts, retries or cancels a job.

    Timeout and interval are integers from 1 to 86400 seconds. A timeout does
    not imply job failure. Use the same instance and serialize submissions:
    the job UUID, Agent session and prior summary ID are not a caller ID.
    Requires the same permissions as job_status and retained summary history.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.wait_job name=Inventory timeout=60 interval=2
    """
    from saltext.mssql.utils import _job_status

    return _job_status.wait(
        name, instance_name, timeout, interval, run_id, __pillar__, connect, execute_query
    )


def _control_job(action, name, instance_name, confirm, test):
    from saltext.mssql.utils import _job_control

    try:
        _job_control.validate(name, instance_name, confirm, test)
    except ValueError:
        return {
            "result": False,
            "changes": {},
            "error": "Require valid names, boolean flags and confirm=True or test=True",
        }
    submitted = False
    try:
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            if _capabilities(conn)["agent_xps"] != 1:
                raise RuntimeError
            job = _job_control.inspect_job(conn, execute_query, action, name)
            changes = {action: job["job_id"]}
            if test:
                return {"result": None, "accepted": False, "changes": changes}
            submitted = True
            _job_control.submit(conn, action, job)
    except Exception:
        return {
            "result": False,
            "changes": {},
            "error": (
                "SQL Agent request failed or outcome uncertain; inspect activity before retrying"
                if submitted
                else "Check Agent availability, sysadmin, EXECUTE and exact local job state"
            ),
        }
    result = {"result": True, "accepted": True, "changes": changes}
    if action == "start_job":
        result["run_id"] = f"{job['job_id']}:{job['session_id']}:{job['history_id']}"
    return result


def start_job(name, instance_name="MSSQLSERVER", confirm=False, test=False):
    """
    Request an enabled, idle local job by exact name. Requires sysadmin and
    ``confirm=True`` unless previewing. Acceptance is not completion. Pass the
    returned ``run_id`` to ``wait_job``; exclude concurrent starts and history
    cleanup because the token is a history watermark, not a reservation.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_agent.start_job name=Nightly test=True
    """
    return _control_job("start_job", name, instance_name, confirm, test)


def stop_job(name, instance_name="MSSQLSERVER", confirm=False, test=False):
    """
    Request cancellation of a running local job by exact name. Requires sysadmin
    and ``confirm=True`` unless previewing. Acceptance does not mean the job has
    stopped. Exclude concurrent restarts; SQL Agent targets a job, not a run.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_agent.stop_job name=Nightly test=True
    """
    return _control_job("stop_job", name, instance_name, confirm, test)


def schedule_list(instance_name="MSSQLSERVER", include_jobs=False):
    """
    Return all visible Agent schedules in ``schedules``, ordered by name and ID.

    Disabled and detached schedules retain the ``schedule_info`` fields.
    Requires SQL Server 2012+ with Agent support and SELECT on msdb.dbo.sysschedules
    and msdb.dbo.sysjobschedules. Set ``include_jobs=True`` to add a ``jobs`` list
    of job_id, name and enabled per schedule (requires SELECT on msdb.dbo.sysjobs).
    An empty list means no visible rows. Failed reads or inconsistent attachment
    counts return ``result=False`` without inventory. No step commands are read.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.schedule_list instance_name=MSSQLSERVER include_jobs=True
    """
    if not isinstance(include_jobs, bool):
        return {"result": False, "error": "include_jobs must be boolean"}
    try:
        _text(instance_name, "instance_name", 16)
    except ValueError:
        return {"result": False, "error": "Invalid instance_name"}
    sql = """
        SELECT s.schedule_id, s.name, CAST(s.enabled AS bit) AS enabled,
               s.freq_type, s.freq_interval, s.freq_subday_type, s.freq_subday_interval,
               s.freq_relative_interval, s.freq_recurrence_factor, s.active_start_time,
               s.active_end_time, s.active_start_date, s.active_end_date,
               ISNULL(x.job_count, 0) AS job_count
        FROM dbo.sysschedules s
        LEFT JOIN (
            SELECT schedule_id, COUNT(*) AS job_count
            FROM dbo.sysjobschedules GROUP BY schedule_id
        ) x ON x.schedule_id = s.schedule_id
        ORDER BY s.name, s.schedule_id
    """
    fields = (
        "schedule_id", "name", "enabled", "freq_type", "freq_interval", "freq_subday_type",
        "freq_subday_interval", "freq_relative_interval", "freq_recurrence_factor",
        "active_start_time", "active_end_time", "active_start_date", "active_end_date", "job_count",
    )
    try:
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            _capabilities(conn)
            schedules = [
                {field: row[field] for field in fields}
                for row in execute_query(conn, sql)["rows"]
            ]
            if include_jobs:
                links = """
                    SELECT x.schedule_id, j.job_id, j.name, CAST(j.enabled AS bit) AS enabled
                    FROM dbo.sysjobschedules x
                    JOIN dbo.sysjobs j ON j.job_id = x.job_id
                    ORDER BY x.schedule_id, j.name, j.job_id
                """
                by_id = {item["schedule_id"]: item for item in schedules}
                for item in schedules:
                    item["jobs"] = []
                for row in execute_query(conn, links)["rows"]:
                    by_id[row["schedule_id"]]["jobs"].append(
                        {
                            "job_id": str(row["job_id"]).lower(),
                            "name": row["name"],
                            "enabled": row["enabled"],
                        }
                    )
                if any(len(item["jobs"]) != item["job_count"] for item in schedules):
                    raise ValueError("Incomplete schedule attachments")
        return {"result": True, "schedules": schedules}
    except Exception:
        return {
            "result": False,
            "error": "Cannot read Agent schedules; check msdb SELECT permissions",
        }
