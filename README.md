# saltext-mssql

Windows-only Salt Extension for local Microsoft SQL Server management.

> **Development status:** under active development. The current branch contains
> an initial functional core, not a production-ready 1.0.0 release. Use the
> [feature matrix](docs/topics/feature-matrix.md) to track completed and pending
> SqlServerDsc porting work.

`saltext-mssql` manages an already-installed SQL Server Database Engine from
the Salt Minion running on the same Windows host. The Salt Master orchestrates
Minions and aggregates results; it never connects to SQL Server directly.

## Scope

- Local SQL Server discovery, inventory, configuration, and diagnostics.
- Databases, files, logins, users, roles, permissions, and endpoints.
- Always On Availability Groups, replicas, listeners, and replication.
- SQL Server Agent jobs, schedules, alerts, operators, and history.
- Backup, restore, verification, and backup history.
- SQL Server Reporting Services / Power BI Report Server configuration where supported.
- Salt Execution Modules, States, Beacons, Grains, Runners, Returners, and orchestration.

The complete porting contract is tracked in
[the SqlServerDsc feature matrix](docs/topics/feature-matrix.md).

## Restrictions

- Does not install, upgrade, patch, repair, or uninstall SQL Server Database Engine.
- Does not manage remote SQL Server instances.
- Does not use PowerShell DSC or SqlServerDsc at runtime.
- Does not use PowerShell Remoting.
- Does not use third-party S3 clients, SDKs, command-line tools, or uploaders.
- S3 backup/restore uses only the native SQL Server S3-compatible connector when supported by the installed version and edition.

## Requirements

- Windows Minion on the same host as SQL Server.
- Salt 3006–3008 and Python 3.11+.
- Microsoft ODBC Driver 18 for SQL Server (preferred) or Driver 17.
- SQL permissions appropriate to the operations being performed.

## Installation

```powershell
py -m pip install saltext.mssql
salt-call --local win_mssql.discover
salt-call --local win_mssql.inventory
```

See [installation](docs/topics/installation.md) and [architecture](docs/topics/architecture.md).

## Database inventory

Use a single Salt call per Minion to retrieve all visible databases with
their owners and files. For example, on an instance named ERP, run

```powershell
salt-call win_mssql.database_list instance_name=ERP detailed=True --out=json
```

The default list skips the file catalog. The detailed list adds `owner`
and a nested `files` array to each database. Both modes use one connection
and one SQL statement regardless of database count. With restricted metadata
visibility, `files` can be empty. File sizes are in whole MiB.

For a single database, `win_mssql.database_info` retains its separate
`database` and `files` keys. Pass `include_files=False` to omit the file
lookup and the `files` key. For a full inventory, replace loops over
`database_info` with the detailed list above.

To inspect server versions on a multi-instance host, run
`salt-call win_mssql.inventory max_workers=4`. Discovery runs once per
invocation. Up to four local probes run concurrently with independent
connections and five-second login and statement timeouts. Results stay in
discovery order and include per-instance errors. Set `max_workers=1` for
sequential polling.

## Example

```yaml
erp_database:
  win_mssql_database.present:
    - name: ERP
    - instance_name: MSSQLSERVER
    - recovery_model: FULL
    - compatibility_level: 160
```

See [direct permissions](docs/topics/permissions.md) for server, database, schema, object
and endpoint policies.

See [SQL Agent notifications](docs/topics/agent.md) for operators, fail-safe duty and alerts.
The [SQL Agent jobs guide](docs/topics/agent-jobs.md) shows a T-SQL step with a weekly schedule.
See [Always On](docs/topics/always-on.md) for a staged two-replica WSFC deployment.
See [distribution and reporting](docs/topics/distribution-reporting.md) for local replication, SSRS and PBIRS.
See [instance settings](docs/topics/instance-settings.md) for aliases, directories, startup trace flags and Database Mail.
See [Windows host configuration](docs/topics/windows-host.md) for SQL TLS, service identities and firewall rules.

States are designed to be idempotent and support Salt test mode. Destructive
operations such as database deletion require explicit opt-in.

## Development

This repository is generated and maintained with the official
[salt-extension-copier](https://github.com/salt-extensions/salt-extension-copier)
template. Keep `.copier-answers.yml` and use Copier for template updates.
