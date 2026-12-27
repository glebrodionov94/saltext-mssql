# SQL Server Agent jobs and schedules

Use these states on the Windows Minion hosting SQL Server. They configure
SQL Server Agent through local ODBC. They never invoke a job directly.

## A weekly T-SQL job

Save as `agent_jobs.sls` in the Salt file root. This example creates a disabled
job with one read-only step and attaches a schedule for Monday and Friday
at 01:30 server time. Set the job's `enabled` to true after reviewing the step,
job owner and schedule. A running SQL Server Agent service is required for execution.

```yaml
inventory_job:
  win_mssql_agent_job.present:
    - name: Inventory
    - description: Check database availability
    - enabled: false

inventory_check:
  win_mssql_agent_job.step_present:
    - name: Check databases
    - job_name: Inventory
    - database_name: master
    - command: |
        SELECT name, state_desc FROM sys.databases ORDER BY name;
    - retry_attempts: 2
    - retry_interval: 5
    - require:
      - win_mssql_agent_job: inventory_job

inventory_weekly:
  win_mssql_agent_schedule.present:
    - name: Inventory weekly
    - frequency: weekly
    - weekdays: [mon, fri]
    - every: 1
    - start_time: "01:30:00"
    - enabled: true

inventory_link:
  win_mssql_agent_schedule.attached:
    - name: Inventory weekly
    - job_name: Inventory
    - require:
      - win_mssql_agent_job: inventory_check
      - win_mssql_agent_schedule: inventory_weekly
```

For a named instance, specify the same `instance_name` in every state.

```powershell
salt-call --local state.apply agent_jobs test=True
salt-call --local state.apply agent_jobs
salt-call --local state.apply agent_jobs
salt-call --local win_mssql_agent.job_info Inventory
salt-call --local win_mssql_agent.step_info 'Check databases' Inventory
salt-call --local win_mssql_agent.schedule_info 'Inventory weekly'
salt-call --local win_mssql_agent.attachment_info 'Inventory weekly' Inventory
```

## Behavior

| Salt state | Behavior |
|---|---|
| `win_mssql_agent_job.present` | Adds a local target if missing. New jobs default to disabled. Omitted properties on existing jobs stay unchanged. |
| `win_mssql_agent_job.step_present` | Appends a named T-SQL step or updates the matching step by its current ID. `command` is required. Retry intervals are in minutes. |
| `win_mssql_agent_schedule.present` | By default runs once per selected day. Use `daily` with no weekdays or `weekly` with a list of three-letter English weekdays. `every` counts days or weeks and defaults to 1. Quote the local time as HH:MM:SS. |
| `win_mssql_agent_schedule.attached` | Links one schedule and one job. Both must exist and have the same owner when attached. |

Use Salt requisites to order new steps. Existing steps are never moved. Optional
`on_success_action` and `on_fail_action` accept 1 (quit successfully), 2 (quit
with failure) or 3 (continue to the next step). The default SQL Agent success
action ends the job, so specify 3 on intermediate steps that must continue.
Unless supplied, the start date and end time are retained. The end date is not managed. Updating a
schedule attached to multiple jobs requires `allow_shared_update: true`.
This flag permits a shared change, not an ownership mismatch. The schedule and
all linked jobs must have the same owner. Both preview and apply reject an
unknown or conflicting owner, including on an existing attachment. Check the
owner SIDs in `msdb.dbo.sysjobs` and `msdb.dbo.sysschedules` before retrying.
Salt does not transfer ownership. Inspection remains available during drift.

For removal use `win_mssql_agent_schedule.detached` followed by
`win_mssql_agent_schedule.absent`. Detaching an existing link requires matching
owners and verifies that the original schedule ID still exists. An already
missing link needs no write, even if a parent has been removed. Deletion fails
while any job is attached. Use `win_mssql_agent_job.step_absent` for one step.
SQL Agent may renumber subsequent steps and update references. Deleting a job
with `win_mssql_agent_job.absent` removes its steps and retains schedules and
history. All four removal states require `allow_drop: true`.

Execution functions under `win_mssql_agent` are `manage_job`, `manage_step`,
`manage_schedule` and `manage_attachment`. Use `ensure=present` or `ensure=absent`
with `test=True` to preview or `confirm=True` to apply. Each state verifies its
writes within its own SQL transaction. A later state failure does not roll back
earlier states. Creation verifies the default disabled flag before commit; a
later run without `enabled` preserves the existing value. Operator, alert and
email subscription changes also hold catalog locks from lookup through
verification. Registry-backed fail-safe settings are not transactional.
Multiserver jobs and non-T-SQL steps are outside this implementation.

If rollback also fails after a statement, verification or commit error, the
state comment reports the primary failure and `rollback outcome uncertain`.
Empty changes do not prove that nothing was written. Salt does not replay the
write. Inspect the affected resources on the same instance before retrying.

## Calendar modes and history

| frequency | SQL Agent type | Additional inputs |
| --- | --- | --- |
| `once` | 1 | Required quoted `start_date: "2030-01-02"`; no repeat or end time |
| `daily`, `weekly` | 4, 8 | As above |
| `monthly` | 16 | `day: 1` through 31 (short months may skip a run) |
| `monthly_relative` | 32 | `day`: sun through sat, day, weekday or weekend; `occurrence`: first, second, third, fourth or last |
| Startup, idle | 64, 128 | Unsupported for management; inspect only |

Use a quoted local `start_time` in every mode. Recurring schedules accept
`every` (1-999 days, weeks or months), optional `start_date` (1990 or later)
and `end_time` after the start. Use `subday` with `subday_interval`:
seconds (10-86399), minutes (1-1439), hours (1-23). Omitting the pair
returns to once per selected day. Review the numeric msdb fields in preview.

```yaml
Inventory month end:
  win_mssql_agent_schedule.present:
    - frequency: monthly_relative
    - day: weekday
    - occurrence: last
    - start_time: "08:00:00"
    - subday: minutes
    - subday_interval: 30
    - end_time: "17:00:00"
```

```powershell
salt-call --local win_mssql_agent.job_history server_timezone='Eastern Standard Time' job_name=Inventory since=2026-01-01T00:00:00Z limit=25
```

Requires SQL Server 2016+, Agent XPs and msdb history access. Supply the actual
Windows zone of the SQL host. Agent stores local wall time; AT TIME ZONE uses
Windows DST rules and cannot distinguish repeated fall-back times. Filter UTC
starts with inclusive `since` and exclusive `until`. Reuse `next_before_id` as
`before_id` with unchanged filters until null (descending instance ID, default
100 entries, maximum 500). Step zero is the job summary. Includes retries,
outcome and duration in seconds, not commands or messages. Only current jobs
are joined. Historical results do not prove Agent is currently running.

## Permissions and security

The [Agent prerequisites](agent.md) apply. The effective account needs SELECT
on the relevant tables in `msdb` (`sysjobs`, `sysjobservers`, `sysjobsteps`,
`sysschedules`, `sysjobschedules`) and EXECUTE on the selected Agent procedures.
Use an appropriate SQL Agent fixed database role for jobs owned by the account.
SQL Server enforces ownership restrictions. Managing another login's jobs can
require sysadmin. New jobs and schedules use the connecting login as owner.

Restrict access to Salt states and execution functions. Treat job commands as
privileged input. Step inspection and diffs omit the command, but Salt arguments,
the SLS and SQL Server metadata can expose it. Do not put credentials in commands.

## References

- Microsoft Learn [sp_add_job](https://learn.microsoft.com/en-us/sql/relational-databases/system-stored-procedures/sp-add-job-transact-sql) and [sp_add_jobstep](https://learn.microsoft.com/en-us/sql/relational-databases/system-stored-procedures/sp-add-jobstep-transact-sql)
- Microsoft Learn [sp_add_schedule](https://learn.microsoft.com/en-us/sql/relational-databases/system-stored-procedures/sp-add-schedule-transact-sql) and [sp_attach_schedule](https://learn.microsoft.com/en-us/sql/relational-databases/system-stored-procedures/sp-attach-schedule-transact-sql)
