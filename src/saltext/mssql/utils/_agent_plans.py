"""Read SQL Agent metadata and plan parameterized stored procedure calls."""

from dataclasses import dataclass
from dataclasses import field
from datetime import datetime

from saltext.mssql.utils import _operation
from saltext.mssql.utils._sql import execute_query


class AgentError(ValueError):
    """Controlled SQL Agent diagnostic."""


@dataclass
class Plan:
    """One resource snapshot and its ordered writes. Never expose calls via Salt."""

    current: dict | None
    changes: dict = field(default_factory=dict)
    calls: list = field(default_factory=list, repr=False)
    pending: str = ""
    attachment_schedule_id: int | None = None

    def call(self, proc, **arguments):
        self.calls.append((proc, arguments))


def _one(conn, statement, *params):
    rows = execute_query(conn, statement, params)["rows"]
    if len(rows) > 1:
        raise ValueError("Ambiguous SQL Agent resource name")
    return rows[0] if rows else None


def _text(value, label, limit=128):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise AgentError(f"{label} must be a non-empty string without NUL characters")
    if limit is not None and len(value.encode("utf-16-le")) > limit * 2:
        raise AgentError(f"{label} exceeds nvarchar({limit})")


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


_RELATIVE_DAYS = {name: index for index, name in enumerate(_DAYS, 1)}
_RELATIVE_DAYS.update(day=8, weekday=9, weekend=10)
_OCCURRENCES = {"first": 1, "second": 2, "third": 4, "fourth": 8, "last": 16}
_SUBDAY = {"seconds": (2, 10, 86399), "minutes": (4, 1, 1439), "hours": (8, 1, 23)}


def _clock(value):
    if not isinstance(value, str) or len(value) != 8:
        raise ValueError("Use quoted HH:MM:SS times")
    return int(datetime.strptime(value, "%H:%M:%S").strftime("%H%M%S"))


def _frequency(frequency, start_time, every, weekdays, start_date, day, occurrence,
               subday, subday_interval, end_time):
    fields = {"active_start_time": _clock(start_time), "freq_subday_type": 1}
    if frequency != "weekly" and weekdays is not None:
        raise ValueError("weekdays requires weekly")
    if frequency not in ("monthly", "monthly_relative") and day is not None:
        raise ValueError("day requires a monthly schedule")
    if frequency != "monthly_relative" and occurrence is not None:
        raise ValueError("occurrence requires monthly_relative")
    if start_date is not None or frequency == "once":
        if not isinstance(start_date, str) or len(start_date) != 10:
            raise ValueError("Use a quoted YYYY-MM-DD start_date")
        date = datetime.strptime(start_date, "%Y-%m-%d")
        if date.year < 1990:
            raise ValueError("start_date must be 1990 or later")
        fields["active_start_date"] = int(date.strftime("%Y%m%d"))
    if frequency == "once":
        if any(x is not None for x in (every, subday, subday_interval, end_time)):
            raise ValueError("One-time schedules cannot repeat or have end_time")
        fields.update(freq_type=1, freq_interval=0, freq_recurrence_factor=0)
        return fields
    every = 1 if every is None else every
    _number(every, "every", 1, 999)
    if subday is not None:
        if not isinstance(subday, str) or subday not in _SUBDAY:
            raise ValueError("Unsupported subday; use seconds, minutes or hours")
        unit, low, high = _SUBDAY[subday]
        _number(subday_interval, "subday_interval", low, high)
        fields.update(freq_subday_type=unit, freq_subday_interval=subday_interval)
    elif subday_interval is not None:
        raise ValueError("subday_interval requires subday")
    if end_time is not None:
        fields["active_end_time"] = _clock(end_time)
        if fields["active_end_time"] <= fields["active_start_time"]:
            raise ValueError("end_time must follow start_time")
    if frequency == "monthly":
        _number(day, "day", 1, 31)
        fields.update(freq_type=16, freq_interval=day, freq_recurrence_factor=every)
    elif frequency == "monthly_relative":
        if not isinstance(day, str) or day not in _RELATIVE_DAYS:
            raise ValueError("Use sun through sat, day, weekday or weekend")
        if not isinstance(occurrence, str) or occurrence not in _OCCURRENCES:
            raise ValueError("Use first, second, third, fourth or last")
        fields.update(freq_type=32, freq_interval=_RELATIVE_DAYS[day],
                      freq_relative_interval=_OCCURRENCES[occurrence], freq_recurrence_factor=every)
    elif frequency == "daily":
        fields.update(freq_type=4, freq_interval=every, freq_recurrence_factor=0)
    elif frequency == "weekly" and isinstance(weekdays, (list, tuple)) and weekdays:
        mask = 0
        for day in weekdays:
            if not isinstance(day, str) or day.lower() not in _DAYS:
                raise ValueError("Use weekday abbreviations sun through sat")
            mask |= _DAYS[day.lower()]
        fields.update(freq_type=8, freq_interval=mask, freq_recurrence_factor=every)
    else:
        raise ValueError("Unsupported frequency or missing weekly weekdays")
    return fields


def _schedule(conn, name):
    _text(name, "schedule_name")
    row = _one(
        conn,
        """
        SELECT s.schedule_id, s.name, s.originating_server_id,
               CASE WHEN EXISTS (
                   SELECT 1 FROM dbo.sysjobschedules x WITH (HOLDLOCK)
                   LEFT JOIN dbo.sysjobs j WITH (HOLDLOCK) ON j.job_id = x.job_id
                   WHERE x.schedule_id = s.schedule_id
                     AND (j.owner_sid IS NULL OR j.owner_sid <> s.owner_sid)
               ) THEN NULL ELSE s.owner_sid END AS owner_sid,
               CAST(s.enabled AS bit) AS enabled, s.freq_type, s.freq_interval,
               s.freq_subday_type, s.freq_subday_interval, s.freq_relative_interval,
               s.freq_recurrence_factor, s.active_start_time, s.active_end_time,
               s.active_start_date, s.active_end_date,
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
    start_date=None,
    day=None,
    occurrence=None,
    subday=None,
    subday_interval=None,
    end_time=None,
):
    """Manage named calendar schedules without implicitly changing other jobs."""
    fields = _properties(ensure, enabled=enabled)
    options = (frequency, start_time, every, weekdays, start_date, day, occurrence,
               subday, subday_interval, end_time)
    if ensure == "present":
        fields.update(_frequency(*options))
    elif any(x is not None for x in options):
        raise ValueError("Only present accepts schedule properties")
    row = _schedule(conn, name)
    if row:
        # A NULL effective owner also covers a conflicting or invisible linked job.
        owner = row.pop("owner_sid")
        if ensure != "info" and not owner:
            raise ValueError("The SQL Agent schedule and all linked jobs must have the same owner")
        unit = row["freq_subday_type"]
        if ensure != "info" and (
            row["freq_type"] not in (1, 4, 8, 16, 32) or unit not in (1, 2, 4, 8)
            or (unit != 1 and not row.get("freq_subday_interval"))
        ):
            raise ValueError("Unsupported Agent schedule type or subday interval")
        if ensure == "present":
            if unit != 1 and subday is None:
                fields["freq_subday_interval"] = 0
            if row["freq_type"] == 32 and frequency != "monthly_relative":
                fields["freq_relative_interval"] = 0
            if subday and fields["active_start_time"] >= fields.get(
                "active_end_time", row.get("active_end_time", 235959)
            ):
                raise ValueError("Specify end_time after start_time")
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
    if parent and target and (ensure == "present" or (ensure == "absent" and current)):
        if not parent["owner_sid"] or parent["owner_sid"] != target["owner_sid"]:
            raise ValueError("The SQL Agent job and schedule must have the same owner")
    plan = _plan(current, ensure, {})
    if parent and target:
        plan.attachment_schedule_id = target["schedule_id"]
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
        plan.call("dbo.sp_attach_schedule", job_name=job_name, schedule_name=name)
    return plan


_METHOD_NAMES = {0: "None", 1: "NotifyEmail", 2: "Pager", 4: "NetSend", 7: "NotifyAll"}
_METHODS = {name.lower(): mask for mask, name in _METHOD_NAMES.items()}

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


def validate_failsafe(ensure, name=None, notification_method=None, allow_replace=False):
    if type(allow_replace) is not bool:
        raise AgentError("allow_replace must be a boolean")
    if ensure != "info":
        _text(name, "operator_name")
        if "%" in name:
            raise AgentError("Operator names cannot contain %")
    if notification_method is not None:
        if (
            ensure != "present"
            or not isinstance(notification_method, str)
            or notification_method.lower() not in _METHODS
        ):
            raise AgentError("Use None, NotifyEmail, Pager, NetSend or NotifyAll with present")


def failsafe(conn, ensure, name=None, notification_method=None, allow_replace=False):
    """Plan a change to the single fail-safe assignment, never to the operator itself."""
    access = _one(
        conn,
        """SELECT IS_SRVROLEMEMBER('sysadmin') AS is_admin,
                  OBJECT_ID(N'master.dbo.sp_MSsetalertinfo') AS setter""",
    )
    if not access or access["is_admin"] != 1:
        raise AgentError("SQL Agent fail-safe configuration requires sysadmin")
    current = _one(conn, _FAILSAFE_READ)
    if current is None:
        raise RuntimeError("Cannot read the SQL Agent fail-safe configuration")
    if not current["name"]:
        current = None
    if ensure == "info":
        if current:
            mask = current["notification_method"]
            method = _METHOD_NAMES.get(mask) if type(mask) is int else None
            current = dict(current, settings={"notification_method": method} if method else None)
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
            raise AgentError("Replacing the fail-safe operator requires allow_replace=True")
        mask = (current or {}).get("notification_method", 0)
        if notification_method is not None:
            mask = _METHODS[notification_method.lower()]
        plan = _plan(current, ensure, {"name": name, "notification_method": mask})
        if not operator:
            plan.pending = "The fail-safe operator must exist first"
            operator = {}
    if plan.changes:
        if access["setter"] is None:
            raise AgentError("This SQL Server build does not expose sp_MSsetalertinfo")
        plan.call(
            "master.dbo.sp_MSsetalertinfo",
            failsafeoperator=name,
            notificationmethod=mask,
            failsafeemailaddress=operator.get("email_address") or "",
            failsafepageraddress=operator.get("pager_address") or "",
            failsafenetsendaddress=operator.get("netsend_address") or "",
        )
    return plan

def submit(function, test, ensure, allow_drop=False, **kwargs):
    """Guard destructive intent before invoking a public Agent execution function."""
    if type(test) is not bool or type(allow_drop) is not bool or ensure not in ("present", "absent"):
        return _operation.outcome("failed", "Invalid ensure, test or allow_drop", stage="validate")
    if ensure == "absent" and not allow_drop:
        return _operation.outcome("failed", "Removing SQL Agent configuration requires allow_drop=True",
                                  stage="validate")
    try:
        return function(ensure=ensure, confirm=not test, test=test, **kwargs)
    except Exception:
        return _operation.outcome("failed", "SQL Agent operation failed; inspect before retrying.")
