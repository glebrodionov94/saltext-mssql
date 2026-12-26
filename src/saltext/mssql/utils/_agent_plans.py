"""Read SQL Agent metadata and plan parameterized stored procedure calls."""

from dataclasses import dataclass
from dataclasses import field
from datetime import datetime

from saltext.mssql.utils._sql import execute_query


@dataclass
class Plan:
    """One resource snapshot and its ordered writes. Never expose calls via Salt."""

    current: dict | None
    changes: dict = field(default_factory=dict)
    calls: list = field(default_factory=list, repr=False)
    pending: str = ""

    def call(self, proc, **arguments):
        self.calls.append((proc, arguments))


def _one(conn, statement, *params):
    rows = execute_query(conn, statement, params)["rows"]
    if len(rows) > 1:
        raise ValueError("Ambiguous SQL Agent resource name")
    return rows[0] if rows else None


def _text(value, label, limit=128):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{label} must be a non-empty string without NUL characters")
    if limit is not None and len(value.encode("utf-16-le")) > limit * 2:
        raise ValueError(f"{label} exceeds nvarchar({limit})")


def _number(value, label, lower=0, upper=2147483647):
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f"{label} must be an integer from {lower} to {upper}")


def _properties(ensure, **fields):
    result = {key: value for key, value in fields.items() if value is not None}
    if result and ensure != "present":
        raise ValueError("Only present accepts resource properties")
    if "enabled" in result and not isinstance(result["enabled"], bool):
        raise ValueError("enabled must be a boolean")
    return result


def _plan(row, ensure, fields):
    """Report only managed changes and keep T-SQL text out of every Salt return."""
    public = None if row is None else {k: v for k, v in row.items() if k != "command"}
    plan = Plan(public)
    if ensure == "info":
        return plan
    if ensure == "absent":
        if row is not None:
            plan.changes["exists"] = {"old": True, "new": False}
        return plan
    if row is None:
        plan.changes["exists"] = {"old": False, "new": True}
    for key, value in fields.items():
        if row is None or value != row[key]:
            if key == "command":
                plan.changes[key] = {"changed": True}
            else:
                plan.changes[key] = {"old": None if row is None else row[key], "new": value}
    return plan


def _job(conn, name):
    _text(name, "job_name")
    if "%" in name:
        raise ValueError("Job names cannot contain %")
    row = _one(
        conn,
        """
        SELECT j.name, CAST(j.enabled AS bit) AS enabled, j.description,
               j.originating_server_id, j.owner_sid, j.start_step_id,
               CASE WHEN EXISTS (SELECT 1 FROM dbo.sysjobservers t WITH (HOLDLOCK)
                                 WHERE t.job_id = j.job_id AND t.server_id = 0)
                    THEN 1 ELSE 0 END AS local_target,
               CASE WHEN EXISTS (SELECT 1 FROM dbo.sysjobservers t WITH (HOLDLOCK)
                                 WHERE t.job_id = j.job_id AND t.server_id <> 0)
                    THEN 1 ELSE 0 END AS remote_target
        FROM dbo.sysjobs j WITH (HOLDLOCK) WHERE j.name = ?
        """,
        name,
    )
    if row and (row.pop("originating_server_id") != 0 or row.pop("remote_target")):
        raise ValueError("Multiserver SQL Agent jobs are unsupported")
    return row


def job(conn, ensure, name, enabled=None, description=None):
    """Converge both the job and its local target, preserving unmanaged properties."""
    fields = _properties(ensure, enabled=enabled, description=description)
    if description is not None:
        _text(description, "description", 512)
    row = _job(conn, name)
    if row:
        row.pop("owner_sid")
    if ensure == "present" and not row:
        fields.setdefault("enabled", False)
    plan = _plan(row, ensure, fields)
    if ensure == "absent" and row:
        plan.call("dbo.sp_delete_job", job_name=name, delete_unused_schedule=0, delete_history=0)
    if ensure == "present":
        if row is None:
            plan.call("dbo.sp_add_job", job_name=name, **fields)
        elif plan.changes:
            plan.call("dbo.sp_update_job", job_name=name, **fields)
        if not row or not row["local_target"]:
            plan.changes["local_target"] = {"old": False, "new": True}
            plan.call("dbo.sp_add_jobserver", job_name=name, server_name="(LOCAL)")
    return plan


def step(
    conn,
    ensure,
    job_name,
    name,
    command=None,
    database_name=None,
    retry_attempts=None,
    retry_interval=None,
    on_success_action=None,
    on_fail_action=None,
):
    """Use a stable name to locate the current step ID. Never insert by ordinal."""
    _text(name, "step_name")
    fields = _properties(
        ensure,
        command=command,
        database_name=database_name,
        retry_attempts=retry_attempts,
        retry_interval=retry_interval,
        on_success_action=on_success_action,
        on_fail_action=on_fail_action,
    )
    if ensure == "present":
        _text(command, "command", None)
    if database_name is not None:
        _text(database_name, "database_name")
    for key in ("retry_attempts", "retry_interval"):
        if key in fields:
            _number(fields[key], key)
    for key in ("on_success_action", "on_fail_action"):
        if key in fields:
            _number(fields[key], key, 1, 3)
    parent = _job(conn, job_name)
    row = None
    if parent:
        row = _one(
            conn,
            """
            SELECT s.step_id, s.step_name, s.subsystem, s.command, s.database_name,
                   s.retry_attempts, s.retry_interval, s.on_success_action, s.on_fail_action
            FROM dbo.sysjobsteps s WITH (HOLDLOCK)
            JOIN dbo.sysjobs j ON j.job_id = s.job_id
            WHERE j.name = ? AND s.step_name = ?
            """,
            job_name,
            name,
        )
    if row:
        _number(row["step_id"], "step_id", 1)
        if row["subsystem"] != "TSQL" and ensure != "info":
            raise ValueError("Only TSQL job steps can be managed")
    plan = _plan(row, ensure, fields)
    if not plan.changes:
        return plan
    if not parent:
        plan.pending = "The SQL Agent job must exist first"
    if ensure == "absent":
        plan.call("dbo.sp_delete_jobstep", job_name=job_name, step_id=row["step_id"])
    elif row:
        plan.call("dbo.sp_update_jobstep", job_name=job_name, step_id=row["step_id"], **fields)
    else:
        plan.call("dbo.sp_add_jobstep", job_name=job_name, step_name=name, subsystem="TSQL", **fields)
    return plan


_DAYS = {"sun": 1, "mon": 2, "tue": 4, "wed": 8, "thu": 16, "fri": 32, "sat": 64}


def _frequency(frequency, start_time, every, weekdays):
    _number(every, "every", 1)
    if not isinstance(start_time, str) or len(start_time) != 8:
        raise ValueError("start_time must be a quoted HH:MM:SS string")
    clock = datetime.strptime(start_time, "%H:%M:%S")
    fields = {"active_start_time": int(clock.strftime("%H%M%S")), "freq_subday_type": 1}
    if frequency == "daily" and weekdays is None:
        fields.update(freq_type=4, freq_interval=every, freq_recurrence_factor=0)
    elif frequency == "weekly" and isinstance(weekdays, (list, tuple)) and weekdays:
        mask = 0
        for day in weekdays:
            if not isinstance(day, str) or day.lower() not in _DAYS:
                raise ValueError("Use weekday abbreviations sun through sat")
            mask |= _DAYS[day.lower()]
        fields.update(freq_type=8, freq_interval=mask, freq_recurrence_factor=every)
    else:
        raise ValueError("Use daily without weekdays or weekly with a nonempty weekday list")
    return fields


def _schedule(conn, name):
    _text(name, "schedule_name")
    row = _one(
        conn,
        """
        SELECT s.schedule_id, s.name, s.owner_sid, s.originating_server_id,
               CAST(s.enabled AS bit) AS enabled, s.freq_type, s.freq_interval,
               s.freq_subday_type, s.freq_recurrence_factor, s.active_start_time,
               (SELECT COUNT(*) FROM dbo.sysjobschedules x WITH (HOLDLOCK)
                WHERE x.schedule_id = s.schedule_id) AS job_count
        FROM dbo.sysschedules s WITH (HOLDLOCK) WHERE s.name = ?
        """,
        name,
    )
    if row and row.pop("originating_server_id") != 0:
        raise ValueError("Multiserver SQL Agent schedules are unsupported")
    return row


def schedule(
    conn,
    ensure,
    name,
    frequency=None,
    start_time=None,
    every=None,
    weekdays=None,
    enabled=None,
    allow_shared_update=False,
):
    """Manage named daily and weekly schedules without implicitly changing other jobs."""
    fields = _properties(ensure, enabled=enabled)
    if ensure == "present":
        fields.update(_frequency(frequency, start_time, 1 if every is None else every, weekdays))
    elif any(x is not None for x in (frequency, start_time, every, weekdays)):
        raise ValueError("Only present accepts schedule properties")
    row = _schedule(conn, name)
    if row:
        row.pop("owner_sid")
        if ensure != "info" and (row["freq_type"] not in (4, 8) or row["freq_subday_type"] != 1):
            raise ValueError("Only daily or weekly schedules running once per day are managed")
    plan = _plan(row, ensure, fields)
    if not plan.changes:
        return plan
    if ensure == "absent":
        if row["job_count"]:
            raise ValueError("Detach all jobs before deleting a schedule")
        plan.call("dbo.sp_delete_schedule", schedule_id=row["schedule_id"], force_delete=0)
    elif row:
        if row["job_count"] > 1 and allow_shared_update is not True:
            raise ValueError("Updating a shared schedule requires allow_shared_update=True")
        plan.call("dbo.sp_update_schedule", schedule_id=row["schedule_id"], **fields)
    else:
        plan.call("dbo.sp_add_schedule", schedule_name=name, **fields)
    return plan


def attachment(conn, ensure, name, job_name):
    """Attach or detach one schedule without deleting it."""
    parent = _job(conn, job_name)
    target = _schedule(conn, name)
    current = None
    if parent and target:
        current = _one(
            conn,
            """
            SELECT j.name AS job_name, x.schedule_id FROM dbo.sysjobschedules x WITH (HOLDLOCK)
            JOIN dbo.sysjobs j ON j.job_id = x.job_id
            WHERE j.name = ? AND x.schedule_id = ?
            """,
            job_name,
            target["schedule_id"],
        )
    plan = _plan(current, ensure, {})
    if not plan.changes:
        return plan
    if ensure == "absent":
        plan.call(
            "dbo.sp_detach_schedule",
            job_name=job_name,
            schedule_id=target["schedule_id"],
            delete_unused_schedule=0,
        )
    else:
        if not parent or not target:
            plan.pending = "Both the job and schedule must exist first"
        elif parent["owner_sid"] != target["owner_sid"]:
            raise ValueError("The SQL Agent job and schedule must have the same owner")
        plan.call("dbo.sp_attach_schedule", job_name=job_name, schedule_name=name)
    return plan


_METHODS = {"none": 0, "notifyemail": 1, "pager": 2, "netsend": 4, "notifyall": 7}

# Same instance-aware registry values used by Microsoft's SMO AlertSystem.
_FAILSAFE_READ = r"""
    SET NOCOUNT ON;
    DECLARE @operator nvarchar(255), @method int, @rc int;
    EXEC @rc = master.dbo.xp_instance_regread N'HKEY_LOCAL_MACHINE',
        N'SOFTWARE\Microsoft\MSSQLServer\SQLServerAgent', N'AlertFailSafeOperator',
        @param = @operator OUTPUT, @no_output = N'no_output';
    IF ISNULL(@rc, -1) NOT IN (0, 2) THROW 50000, 'Fail-safe operator read failed', 1;
    EXEC @rc = master.dbo.xp_instance_regread N'HKEY_LOCAL_MACHINE',
        N'SOFTWARE\Microsoft\MSSQLServer\SQLServerAgent', N'AlertNotificationMethod',
        @param = @method OUTPUT, @no_output = N'no_output';
    IF ISNULL(@rc, -1) NOT IN (0, 2) THROW 50000, 'Fail-safe method read failed', 1;
    SELECT ISNULL(@operator, N'') AS name, ISNULL(@method, 0) AS notification_method;
"""


def failsafe(conn, ensure, name=None, notification_method=None, allow_replace=False):
    """Plan a change to the single fail-safe assignment, never to the operator itself."""
    if ensure != "info":
        _text(name, "operator_name")
        if "%" in name:
            raise ValueError("Operator names cannot contain %")
    if notification_method is not None:
        if (
            ensure != "present"
            or not isinstance(notification_method, str)
            or notification_method.lower() not in _METHODS
        ):
            raise ValueError("Use None, NotifyEmail, Pager, NetSend or NotifyAll with present")
    access = _one(
        conn,
        """SELECT IS_SRVROLEMEMBER('sysadmin') AS is_admin,
                  OBJECT_ID(N'master.dbo.sp_MSsetalertinfo') AS setter""",
    )
    if not access or access["is_admin"] != 1:
        raise PermissionError("SQL Agent fail-safe configuration requires sysadmin")
    current = _one(conn, _FAILSAFE_READ)
    if current is None:
        raise RuntimeError("Cannot read the SQL Agent fail-safe configuration")
    if not current["name"]:
        current = None
    if ensure == "info":
        return Plan(current)
    if ensure == "absent":
        if not current or current["name"] != name:
            return Plan(current)
        plan = _plan(current, ensure, {})
        operator = {}
        name, mask = "", 0
    else:
        operator = _one(
            conn,
            """SELECT name, email_address, pager_address, netsend_address
               FROM dbo.sysoperators WHERE name = ?""",
            name,
        )
        if operator:
            name = operator["name"]
        if current and current["name"] != name and allow_replace is not True:
            raise ValueError("Replacing the fail-safe operator requires allow_replace=True")
        mask = (current or {}).get("notification_method", 0)
        if notification_method is not None:
            mask = _METHODS[notification_method.lower()]
        plan = _plan(current, ensure, {"name": name, "notification_method": mask})
        if not operator:
            plan.pending = "The fail-safe operator must exist first"
            operator = {}
    if plan.changes:
        if access["setter"] is None:
            raise RuntimeError("This SQL Server build does not expose sp_MSsetalertinfo")
        plan.call(
            "master.dbo.sp_MSsetalertinfo",
            failsafeoperator=name,
            notificationmethod=mask,
            failsafeemailaddress=operator.get("email_address") or "",
            failsafepageraddress=operator.get("pager_address") or "",
            failsafenetsendaddress=operator.get("netsend_address") or "",
        )
    return plan
