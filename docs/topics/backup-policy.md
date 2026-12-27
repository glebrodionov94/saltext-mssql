# Native backup policies with SQL Server Agent

Run on the Windows SQL host. No Windows task, uploader, job invocation or
service change is performed. Requires SQL Server 2012+ with Agent running,
Agent XPs, visibility of `sys.dm_server_services`, msdb catalog access and
permission to manage the jobs. The job owner needs backup rights. Use an
online user database. Prepare the directory and grant the SQL Server service
account write access. Save as `backup.sls` (replace App and paths):

```yaml
app-full:
  win_mssql_backup_policy.managed:
    - database: App
    - destination: 'D:\Backup\App-full'
    - backup_type: full
    - enabled: false

app-full-calendar:
  win_mssql_backup_schedule.managed:
    - name: app-full
    - frequency: daily
    - start_time: "02:00:00"
    - require:
      - win_mssql_backup_policy: app-full
```

Preview with `salt-call --local state.apply backup test=True`. Apply without
`test=True` and repeat to check convergence. The job defaults to disabled;
review its owner and step before enabling. The schedule defaults to enabled.
Use the same `instance_name` on both states. Each state verifies changes in
its own transaction. Calendar inputs follow [Agent schedules](agent-jobs.md).
Use a separate policy per schedule and backup type.

- `full` and `log` accept `copy_only: true`; `differential` does not. Log
  backups require FULL or BULK_LOGGED recovery. Establish a normal full backup
  before relying on differential or log backups. A copy-only full does not
  establish a differential base. The state does not inspect the backup chain.
- `destination` is a prefix, not a file. Each run appends a new GUID and
  `.bak` or `.trn`. Use a drive-qualified Windows prefix or a credential-free
  native S3 prefix such as `s3://storage.example.org:9000/backups/App-full`
  (supported SQL Server 2022+ edition required). Provision the matching SQL
  credential, TLS trust and object permissions separately. No embedded keys,
  query strings, UNC paths or SQL Agent tokens. Limit prefixes to 218 UTF-16
  units. Retention and remote lifecycle rules are external.
- Policy names use ASCII letters, digits, underscores and hyphens (1-90).
  Reserve `Salt backup: NAME`, the matching ` calendar` suffix and the job
  description marker exclusively for this provider. Do not edit them or
  attach unrelated schedules. Unexpected steps, markers and links block
  reconciliation. Do not share calendars; shared drift is rejected. Removal
  detaches only this job and retains a shared calendar.

Remove in this order, in place of the creation SLS:

```yaml
remove-calendar:
  win_mssql_backup_schedule.absent:
    - name: app-full
    - allow_drop: true

remove-backup:
  win_mssql_backup_policy.absent:
    - name: app-full
    - allow_drop: true
    - require:
      - win_mssql_backup_schedule: remove-calendar
```

For removal previews run the calendar state first; the job refuses deletion
while still attached. Removing configuration does not delete media. A green
state verifies only configuration. Inspect Agent history and backup metadata
for actual completion. `WITH CHECKSUM` is not media verification: separately
run `win_mssql_backup.verify_backup` on the generated file and test restores.
