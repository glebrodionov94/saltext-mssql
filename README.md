# saltext-mssql

Windows-only Salt Extension for local Microsoft SQL Server management.

**Development snapshot, not a 1.0 release.** Start with the
[support matrix and test evidence](docs/topics/support.md),
[SqlServerDsc migration and loader reference](docs/topics/migration.md) and
[operations and recovery runbook](docs/topics/operations.md).

`saltext-mssql` manages an already-installed SQL Server Database Engine from
the Salt Minion running on the same Windows host. The Salt Master orchestrates
Minions and aggregates results; it never connects to SQL Server directly.

## Scope

The [porting matrix](docs/topics/feature-matrix.md) tracks intended coverage,
not verified support. Start with discovery and read-only inventory. Qualify
configuration, database and [principal changes](docs/topics/principals.md),
Agent, audit, backup and [restore chains](docs/topics/restore.md) separately.
[File and filegroup management](docs/topics/storage.md) is an explicit state,
not a side effect of inventory. Always On, replication, reporting and fleet
workflows need their own test environments.

## Restrictions

- Does not install, upgrade, patch, repair, or uninstall SQL Server Database Engine.
- Does not manage remote SQL Server instances.
- Does not use PowerShell DSC or SqlServerDsc at runtime.
- Does not use PowerShell Remoting.
- Does not use third-party S3 clients, SDKs, command-line tools, or uploaders.
- S3 backup/restore uses only the native SQL Server S3-compatible connector when supported by the installed version and edition.

## Quickstart: inspect a Windows lab instance

Use a Windows Minion with Python 3.11+, Salt 3006+ and `pyodbc>=5.2,<6`
(package requirements, not a tested version range). Install Microsoft ODBC
Driver 18 or 17 separately. The recorded live checks used Salt 3008.2 and
Driver 17. Start with Windows authentication, encryption and certificate
validation. Review [identity and permissions](docs/topics/security.md#read-only-permission-preflight)
before granting access. For SQL logins, [resolve connection credentials](docs/topics/security.md#resolve-once-when-compiling-pillar)
in protected Pillar. Never pass passwords on the command line. The extension
rejects unresolved SDB references in connection profiles.

For an isolated onedir trial, use Salt's Python, not the system `py` launcher.
In a fresh PowerShell session set `$wheel` to the verified local `saltext.mssql`
wheel, `$target` to a new private directory and `$conf` to an absolute, isolated
Salt configuration directory. Use a private `minion` file with a unique ID,
local file and Pillar roots, isolated cache, logs, PKI and extension modules.
Verify the resolved paths first. `--local` does not isolate the SQL target.
Set `$odbcWheel` to a verified `pyodbc` wheel matching Salt's Python and
architecture. Run outside the checkout; this installs neither a system ODBC
driver nor packages into the Minion service.

```powershell
$python = 'C:\Program Files\Salt Project\Salt\Scripts\python.exe'
if ($target -notmatch '^[A-Za-z]:[\\/]' -or (Test-Path -LiteralPath $target)) { throw 'Choose a new target' }
if ($conf -notmatch '^[A-Za-z]:[\\/]' -or !(Test-Path -LiteralPath (Join-Path $conf 'minion') -PathType Leaf)) { throw 'Check the private config' }
& $python -m pip install --no-index --no-deps --target $target $wheel $odbcWheel
if ($LASTEXITCODE) { throw 'Wheel installation failed' }
$env:PYTHONPATH = $target
salt-call --local -c $conf sys.list_functions win_mssql
salt-call --local -c $conf sys.state_doc win_mssql_database.present
```

Check both loaders against the [verified wheel](docs/topics/loader-checks.md).
Stop on a missing function, unexpected package location or failed command.
Run the following reads one at a time. After discovery, check `result`, the
local instance ID and the installed driver before connecting. Replace
`MSSQLSERVER` throughout with the approved local instance name.

```powershell
salt-call --local -c $conf win_mssql.discover
salt-call --local -c $conf win_mssql.server_info instance_name=MSSQLSERVER
salt-call --local -c $conf win_mssql.prerequisites instance_name=MSSQLSERVER
```

Check `server` for identity, build and edition. Inspect each relevant
`requirements` entry: a successful probe is not permission to write. Stop
on missing or unknown rights. Repeat the preflight through the intended Minion
before deployment: an interactive login is not the service identity. See
[installation prerequisites](docs/topics/installation.md) and
[architecture](docs/topics/architecture.md).

## Database inventory

Use a single Salt call per Minion to retrieve all visible databases with
their owners and files. For the default instance, run

```powershell
salt-call --local -c $conf win_mssql.database_list instance_name=MSSQLSERVER detailed=True --out=json
```

The default list skips the file catalog. The detailed list adds `owner`
and a nested `files` array to each database. Both modes use one connection
and one SQL statement regardless of database count. With restricted metadata
visibility, `files` can be empty. File sizes are in whole MiB.

For a single database, `win_mssql.database_info` retains its separate
`database` and `files` keys. Pass `include_files=False` to omit the file
lookup and the `files` key. For a full inventory, replace loops over
`database_info` with the detailed list above.

Only if authorized to probe **all** discovered local instances, run
`salt-call --local -c $conf win_mssql.inventory max_workers=4`. Discovery runs once per
invocation. Up to four local probes run concurrently with independent
connections and five-second login and statement timeouts. Results stay in
discovery order and include per-instance errors. Set `max_workers=1` for
sequential polling, not instance selection. Check each `probe_status` and
`server_info`; the outer `result` alone does not establish connectivity.

For file growth, limits and default filegroup, use `win_mssql_storage.info`
on the selected database. Do not copy inventory sizes into a recurring
`win_mssql_storage.managed` state: `size` is an exact target, not a minimum.

For [custom reads](docs/topics/query.md), provision `saltext_mssql_reader` in
the target database first. `win_mssql.query` accepts a restricted SELECT;
it does not fall back to the connection login. `win_mssql.execute` is a
separate, immediate operation under that login, not a read workaround.

## Preview a disposable database

Save as `lab_db.sls` in the private file root. Replace the name with a
unique, verified unused lab name. Choose a compatibility level supported by
the target engine or omit it. The example uses SQL Server 2019.

```yaml
lab_database:
  win_mssql_database.present:
    - name: SaltLab_Example
    - instance_name: MSSQLSERVER
    - compatibility_level: 150
```

Render first. Check that the only state targets the approved instance and
unused database name. `present` can alter an existing database.

```powershell
salt-call --local -c $conf --retcode-passthrough state.show_sls lab_db
```

Then preview without applying:

```powershell
salt-call --local -c $conf --retcode-passthrough state.apply lab_db test=True
```

Require `result: null` and `changes.created` naming the fixture. A no-op or
an update is unexpected here. Independently confirm the database is still
absent. Preview does not reserve the name. Follow the
[operations runbook](docs/topics/operations.md) before any apply or cleanup.

## Recovery planning

Use `win_mssql_restore.restore_chain` with `test=True` to check an ordered
chain of checksummed backups and the proposed `move` paths on an isolated
instance. Preview reads the media; it does not restore data. Use a new name
and unused files. `stop_at` requires SQL Server 2022+ and qualifying log
metadata. The separate `win_mssql_backup.restore_database` call has **no
preview**. Do not automate either action as recurring highstate.

## Related guides

See [instance configuration](docs/topics/configuration.md) for active versus configured settings.
See [direct permissions](docs/topics/permissions.md) for server, database, schema, object
and endpoint policies.

See [SQL Agent notifications](docs/topics/agent.md) for operators, fail-safe duty and alerts.
The [SQL Agent jobs guide](docs/topics/agent-jobs.md) shows a T-SQL step with a weekly schedule.
See [Always On](docs/topics/always-on.md) for a staged two-replica WSFC deployment.
See [distribution and reporting](docs/topics/distribution-reporting.md) for local replication, SSRS and PBIRS.
See [instance settings](docs/topics/instance-settings.md) for aliases, directories, startup trace flags and Database Mail.
See [Windows host configuration](docs/topics/windows-host.md) for SQL TLS, service identities and firewall rules.

See [backup policies](docs/topics/backup-policy.md), [audit](docs/topics/audit.md),
[monitoring](docs/topics/monitoring.md), [fleet](docs/topics/fleet.md) and
[guarded examples](docs/topics/examples.md).

For release evidence, distinguish [installed loader checks](docs/topics/loader-checks.md),
[native SQL qualification](docs/topics/native-qualification.md) and
[dedicated host and topology checks](docs/topics/lab-gates.md).

## Contributing

This repository is generated and maintained with the official
[salt-extension-copier](https://github.com/salt-extensions/salt-extension-copier)
template. Keep `.copier-answers.yml` and use Copier for template updates.

In an isolated development environment with the project and its `docs`
extra installed, build the reference from the repository root:

```powershell
python -m sphinx -n -W --keep-going -E -b html docs docs/_build/html
```

Review the rendered API and draft changelog. Do not publish credentials,
connection strings, raw Salt returns or vulnerability details in public issues.
