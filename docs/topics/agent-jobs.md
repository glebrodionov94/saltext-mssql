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
| `win_mssql_agent_schedule.present` | Runs once per selected day. Use `daily` with no weekdays or `weekly` with a list of three-letter English weekdays. `every` counts days or weeks and defaults to 1. Quote the local time as HH:MM:SS. |
| `win_mssql_agent_schedule.attached` | Links one schedule and one job. Both must exist and have the same owner when attached. |

Use Salt requisites to order new steps. Existing steps are never moved. Optional
`on_success_action` and `on_fail_action` accept 1 (quit successfully), 2 (quit
with failure) or 3 (continue to the next step). The default SQL Agent success
action ends the job, so specify 3 on intermediate steps that must continue.
An existing schedule retains its start and end dates and end time. Updating a
schedule attached to multiple jobs requires `allow_shared_update: true`.

For removal use `win_mssql_agent_schedule.detached` followed by
`win_mssql_agent_schedule.absent`. Detaching keeps the schedule. Deletion fails
while any job is attached. Use `win_mssql_agent_job.step_absent` for one step.
SQL Agent may renumber subsequent steps and update references. Deleting a job
with `win_mssql_agent_job.absent` removes its steps and retains schedules and
history. All four removal states require `allow_drop: true`.

Execution functions under `win_mssql_agent` are `manage_job`, `manage_step`,
`manage_schedule` and `manage_attachment`. Use `ensure=present` or `ensure=absent`
with `test=True` to preview or `confirm=True` to apply. Each state verifies its
writes within its own SQL transaction. A later state failure does not roll back
earlier states. Multiserver jobs, non-T-SQL steps and monthly or intraday
schedule definitions are outside this implementation.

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
