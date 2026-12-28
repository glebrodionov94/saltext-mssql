# Replication distribution and reporting

Run each stage on the Windows Minion that hosts the service. Apply prerequisites
before previewing dependent stages. Use `test=True` to see changes. Direct
execution writes require `confirm=True`. These states never restart Windows
or a service automatically.

## Local replication distribution

For a dedicated trusted Publisher with a validated local path, pass the
`item.settings` returned by `info` as named arguments to `manage` on the same
instance. No profile or password is exported. A missing SQL result set does
not prove an empty catalog. In `report`, malformed agent timestamps or status
fields invalidate that section: inspect `status: partial` and `issues` even
when `result` is true. Other sections remain available.

The instance has at most one local Distributor. Inspect `item.state` on success;
`exists: false` means no Distributor (`item: null`, local checks in `metadata`).
The database and working directory stay flat because they are the only reusable
settings. The state ID is a label, not an instance selector. Execution preview
returns `status: planned`, `result: true`, `changes: {}` and an old/new `plan`;
a match is `noop`. Only verified changes appear under `changes` on apply.
Compare `progress.planned`, `attempted`, `completed` and `verified` by
procedure name. Only `verified` includes the metadata check; do not replay
an attempted procedure automatically after a failure.

This initial port of SqlReplication manages a single dedicated local
Distributor, its distribution database and the local Publisher registration.
Publications, articles, subscriptions and remote Distributors are outside scope.
The Publisher uses Windows authentication.

Prepare a distribution-capable SQL Server instance with replication components,
SQL Agent and an existing local snapshot directory. Grant the relevant agent
identities access to the directory. Run the state with SQL sysadmin permissions.
The Minion checks the SQL version, edition, local server registration and the
replication component probe before planning changes. Use a fixed local drive,
not a mapped drive, root directory, junction or symbolic link. The Minion
checks path components again before registering or changing the Publisher.
Keep the directory and its parents under trusted administrative control.

If the component check fails, `info` and `manage` return `result: false`
with `status` on read, `diagnostic_status` on management, and a sanitized `error`. Both `present` and `absent` put the
same category at the start of the state comment, even in preview. No change
is planned or attempted after a failed check.

| Status | Meaning and next check |
| --- | --- |
| `missing_components` | The probe returned 0 or the ODBC layer identified SQL Server error 21028 (`replication_not_installed`) during that probe. Check the Replication feature in SQL Server Setup. |
| `permission_denied` | The account lacks sysadmin membership or the operation was denied. Check the effective SQL identity and permissions. |
| `unavailable` | The check failed or returned indeterminate metadata. Check connectivity and probe support before retrying. This is not evidence that Replication is missing. |

A missing feature is not an unconfigured Distributor. Use `report` for partial
observations. Only the component probe can establish `missing_components`;
a failed catalog read or procedure cannot. On a procedure error, inspect the
named procedure and any `progress.completed` before retrying. Provider messages
and SQL arguments are not part of these diagnostics.

Use literal booleans for `test`, `confirm` and `allow_drop`. Omit both
`working_directory` and `admin_link_profile` on removal. An optional profile
must be a nonblank name without surrounding whitespace or control characters.

```yaml
erp_distribution:
  win_mssql_replication.present:
    - instance_name: ERP
    - database: distribution
    - working_directory: 'D:\Replication\Snapshots'
```

Here `ERP` is the SQL instance name. Use `MSSQLSERVER` for the default instance.
The module calls the native procedures in dependency order. SQL Server
generates the distributor administrator password by default. To supply it
during initial registration only, set `admin_link_profile: erp` and provide
a protected Minion Pillar profile.

```sls
win_mssql:
  security:
    replication:
      erp:
        password: 'sdb://vault/secret/sql/distributor'
```

A repeat run preserves the password. A changed snapshot path updates the
Publisher registration without moving files. The module refuses a different
distribution database, a preexisting ordinary database with the same name,
remote or shared distribution and SQL-authenticated Publisher registrations.

The native procedures commit independently. When a later step fails, the
result lists completed procedures. Inspect the topology before retrying.
A fresh plan starts from the actual metadata. The module never uses a forced
dependency bypass. `item.state` includes `database_id` and `database_created`;
a change to either before a write or across a Publisher change stops the plan.
Use exclusive administration: the checks cannot prevent concurrent changes
inside a procedure. A failed operation may have committed; the completed list
only records calls that returned successfully.

SQL Server uses a [Distributor RPC link](https://learn.microsoft.com/en-us/sql/relational-databases/system-stored-procedures/sp-adddistributor-transact-sql?view=sql-server-ver17)
even for local distribution. Before probing the Distributor and in each write
batch, the module checks [sys.servers](https://learn.microsoft.com/en-us/sql/relational-databases/system-catalog-views/sys-servers-transact-sql?view=sql-server-ver17).
A nonlocal `repl_distributor` or Distributor-flagged entry must point to the
registered local server using a recognized SQL provider without a custom
provider string. Remote targets and unverified aliases are refused. Unrelated
linked servers are not queried. These checks assume trusted SQL client aliases,
name resolution and system catalogs; they are not network isolation.

**Removal drops the distribution database and its files.** Back it up and
remove replication dependencies first. Use `win_mssql_replication.absent`
with the same instance and exact database name and explicit `allow_drop: true`.
Remove only a dedicated local configuration that you have verified is unused.
In addition to database flags and snapshots, removal checks the distribution
catalogs `MSpublications`, `MSsubscriptions` and
[MSmerge_subscriptions](https://learn.microsoft.com/en-us/sql/relational-databases/system-tables/msmerge-subscriptions-transact-sql?view=sql-server-ver17).
These local checks cannot inventory subscriber-only activity elsewhere.
Publisher inspection selects non-credential fields from
[MSdistpublishers](https://learn.microsoft.com/en-us/sql/relational-databases/system-tables/msdistpublishers-transact-sql?view=sql-server-ver17)
rather than requesting the login and password returned by `sp_helpdistpublisher`.

```powershell
salt-call --local win_mssql_replication.info instance_name=ERP database=distribution
```

## Standalone Report Server installation

Supported products are SQL Server Reporting Services (`SSRS`) and Power BI
Report Server (`PBIRS`). Use local Windows PowerShell 5.1 and administrator
rights. This setup state installs a missing report server only. It never
installs the SQL Server Database Engine, upgrades editions, repairs or removes
an installation.

Stage the executable on a local fixed volume, in a dedicated directory.
Use SYSTEM, Administrators or TrustedInstaller ownership throughout the path.
Do not grant other principals write or deletion rights to the directory,
its non-root ancestors or the installer. Reparse points and substituted drives
are refused. Setup rechecks the protected path and pinned digest immediately
before launch while holding a read lock. Use the
original filename, SQLServerReportingServices.exe or PowerBIReportServer.exe.
Replace the placeholder with a SHA-256 digest obtained from a trusted source.
The provider verifies the file hash, product metadata and Microsoft
Authenticode signature before launching setup. Select Developer or Evaluation
under the applicable terms. Set the license flag only after accepting them.

```yaml
install_report_server:
  win_mssql_reporting.installed:
    - name: SSRS
    - media_path: 'D:\Media\SQLServerReportingServices.exe'
    - sha256: 'REPLACE_WITH_APPROVED_SHA256'
    - edition: Developer
    - accept_license: true
```

Setup runs quietly with automatic restarts suppressed. Exit code 3010 reports
a pending Windows reboot. An existing installation is detected by service
and registry metadata. No media or license check runs when it is already present.
Start the installed service and verify the WMI provider before continuing.

## Native-mode web applications

The state targets a unique local v14 or later WMI provider. Specify only
the directories and URL prefixes to manage. The following example reserves
loopback HTTP endpoints for a lab.

```yaml
local_reporting_web:
  win_mssql_reporting.managed:
    - name: SSRS
    - settings:
        report_server_directory: ReportServer
        reports_directory: Reports
        report_server_urls:
          - 'http://localhost:8080'
        reports_urls:
          - 'http://localhost:8080'
```

Reservations are additive. Existing URLs are preserved. Wildcard hosts
require `allow_wildcard: true`. Renaming a virtual directory with existing
reservations requires separate maintenance. For HTTPS, provision the
certificate and bindings for both applications first. The state checks the
application, port, exact static IP and certificate eligibility before enabling
enforcement. DNS and wildcard HTTPS reservations cannot establish a matching
IP here. Replace the documentation address below with a local static address.
Independently validate the
certificate, hostnames and end-to-end connectivity. Disabling enforcement
requires `allow_disable: true`.

```yaml
secure_reporting_web:
  win_mssql_reporting.managed:
    - name: PBIRS
    - settings:
        report_server_directory: ReportServer
        reports_directory: Reports
        report_server_urls:
          - 'https://192.0.2.1:443'
        reports_urls:
          - 'https://192.0.2.1:443'
        use_ssl: true
```

## Fresh local catalog

Use this stage for a new report server with no catalog connection. Provide
a local standalone SQL Server Standard or Enterprise engine, including a
compatible Developer edition, and SQL sysadmin permissions. Confirm exact
compatibility with the report server release. The service identity must
already be configured. As in `win_mssql_rs_catalog.plan`, use an ASCII letter
or underscore first, followed by letters, digits or underscores (also `$` for
an instance). Limits: database 100 characters, instance 16. System names and
`distribution` are refused.

```yaml
report_catalog:
  win_mssql_reporting.catalog_present:
    - name: SSRS
    - instance_name: MSSQLSERVER
    - database: ReportServer
```

The provider generates the database creation and service rights scripts locally.
The Minion executes them over the local ODBC connection, verifies ReportServer
and ReportServerTempDB, then binds the service using its Windows identity.
Preview generates the scripts without executing them. Existing databases and
alternate bindings are never adopted or overwritten. A matching catalog pair
and service-identity binding requires no change. Scale-out and migration are
outside scope.

Catalog batches and WMI operations commit independently. A failure can leave
a partially configured server. Review completed steps and recover the affected
databases before retrying. No automatic cleanup drops a partially created catalog.
Schedule a controlled report service restart after configuration. Check
`item.state.configuration.initialized` and verify the portal after restart. A verified
binding alone does not establish service readiness.

```powershell
salt-call --local win_mssql_reporting.info SSRS
salt-call --local win_mssql_reporting.info SSRS configuration=True
```

## Interpreting Reporting Services results

Use `item.id.name` (SSRS or PBIRS) on the same Minion. Local products have
`scope: {}`. An absent installation returns `exists: false, item: null`;
a failed read does not prove absence. Keep the native observations under
`item.state` separate from the nonempty `item.settings` mapping passed as
one `settings` argument. Omit unmanaged fields. Nulls, unknown keys and
empty requests are refused. For example, take `item.settings` from
`win_mssql_reporting.info` with `configuration=True` and compare it with
`win_mssql_reporting.manage` using `test=True`. With unchanged inputs this
returns `result: true`, `status: noop`, `changes: {}`. The equivalent web projection from
`win_mssql_rs_web.info` also excludes empty directories, empty URL sets,
consent and `secure_connection_level` (an integer, not a Boolean policy).
`win_mssql_rs_identity.info` projects matching service names, a nonempty
unattended account and only an enabled, complete SMTP pair for `plan`.
`win_mssql_rs_catalog.info` projects positive writable seconds for
`manage_timeouts`; review and preview share initialization, identity, range
and setter signature checks. `win_mssql_rs_ops.diagnostics include_web=True`
reads `web_enabled` via CIM on a running, initialized installation, not HTTP.

`kind` distinguishes package `checklist`, catalog/key `review`, web/identity
`comparison` and unattended removal `preview`. The latter uses the same
narrow snapshot as apply, not SMTP. Early refusals may only contain an error.
Catalog `script_inputs.DatabaseName` and `ServerVersion` retain native WMI
spelling. A binding comparison marks HTTP.sys ownership unknown and warns
about another application's HTTPS reservation on that port. It cannot prove TLS.

Execution previews return `result: true`, `status: planned`, `changes: {}`
and `plan` with old/new values when drift exists. Only the State maps this
to `result: null` with the plan in `changes`. Verified writes return `applied`.
Setup media, edition, license and catalog selectors stay flat: they are
creation inputs, not update settings. `requested_edition` is not verified.
Web `operations` lists proposed or verified methods, separate from field deltas.

On setup, web or binding failure, inspect `error.code` and `error.stage`.
`partial` carries only verified fields in `changes`; `uncertain` indicates
an unverified outcome. `acknowledged` records method responses or batch counts, not proof of
registration, binding or permissions. `readback: unknown` means inspect first;
never automatically retry. Unattended removal also passes its readback through
the state. `activation.target` distinguishes `windows` from `service`;
`pending: null` means unknown. `recommended` and `restart_required` advise,
never trigger a restart. Catalog creation advises already in preview and a
matching uninitialized binding repeats the advice even without changes.

## Windows integration checks

Run `python -m unittest tests.integration.states.test_win_mssql_distribution_reporting`.
These tests parse PowerShell on Windows and optionally inspect real providers
without executing SQL changes, starting an installer or writing WMI settings.

| Environment variables | Check |
| --- | --- |
| `SALTEXT_MSSQL_DIST_TEST_INSTANCE`, `SALTEXT_MSSQL_DIST_TEST_FOLDER` | Read distribution metadata and preview the desired directory. |
| `SALTEXT_MSSQL_RS_TEST_PRODUCT` | Read a running SSRS or PBIRS configuration and preview a portal directory. |
| `SALTEXT_MSSQL_RS_TEST_MEDIA`, `SALTEXT_MSSQL_RS_TEST_SHA256` | Validate signed SSRS media on a separate clean host. |
| `SALTEXT_MSSQL_RS_TEST_PRODUCT`, `SALTEXT_MSSQL_RS_TEST_FRESH_ENGINE` | Generate scripts for a new catalog on a fresh instance. |

## References

- [SqlServerDsc resources](https://github.com/dsccommunity/SqlServerDsc/tree/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/source/DSCResources)
- [SqlRSSetup](https://github.com/dsccommunity/SqlServerDsc/blob/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/source/Classes/020.SqlRSSetup.ps1)
- [SQL Server distribution procedures](https://learn.microsoft.com/en-us/sql/relational-databases/system-stored-procedures/sp-adddistributor-transact-sql)
- [Publisher registration](https://learn.microsoft.com/en-us/sql/relational-databases/system-stored-procedures/sp-adddistpublisher-transact-sql)
- [Report server WMI database binding](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/configurationsetting-method-setdatabaseconnection)

## Local replication observations

```bash
salt-call --local win_mssql_replication.report instance_name=MSSQLSERVER
```

This opens one local master connection. Remote Distributor names are labels,
not connection targets. Without sysadmin visibility or with an unsafe Distributor
link, the report skips `sp_get_distributor`, marks `distributor` unavailable
and continues local reads with `status: partial`. Otherwise the report uses
`sp_get_distributor`, `sys.databases`,
`msdb.dbo.MSdistpublishers` and local distribution database `MSpublications`,
`MSsubscriptions` and agent history tables. The existing internal component
probe (`sp_MS_replication_installed`, including error 21028) is version dependent.
No peer-only or pull-job history is fetched. Subscription rows collapse articles
with the same identities, type, status and agent. IDs are local to the reported
distribution database; merge sessions are not a merge subscription inventory.
[sys.databases](https://learn.microsoft.com/en-us/sql/relational-databases/system-catalog-views/sys-databases-transact-sql?view=sql-server-ver17)
always returns zero for `is_subscribed`, even on a Subscriber. The report uses
null for this flag. Consult `subscriptions` for locally distributed articles;
`unconfigured` cannot exclude a subscriber-only role.

Expect `partial` for non-sysadmins (metadata filtering), denied or failed reads
and truncation. Inspect `issues`. Permission to execute
[sp_get_distributor](https://learn.microsoft.com/en-us/sql/relational-databases/system-stored-procedures/sp-get-distributor-transact-sql?view=sql-server-ver17)
does not guarantee access to its results. An empty or indeterminate installation
probe is `unavailable`, not evidence of absence. Reads require procedure execution, database
visibility and SELECT on the listed catalogs, agent and history tables. Do not
grant broad access to replication tables just for reporting: they contain secrets.
`unconfigured` differs from `missing_components`. `result` describes collection,
not agent health. Existing dedicated-local management restrictions still apply.

`observed_at_utc` is SQL UTC at collection start. `event_time` is server local
history time (merge: session end or start). `outcome` maps the last recorded
runstatus; `stale` means older than 900 seconds, not failure (consider schedules).
`age_seconds` uses SQL Server local time and includes fractional seconds.
Missing or future history has unknown (`null`) staleness. `lag_ms` measures
one stage of delivery, not queue depth, history age or end-to-end delay:

- [Log Reader](https://learn.microsoft.com/en-us/sql/relational-databases/system-tables/mslogreader-history-transact-sql?view=sql-server-ver17):
  `delivery_latency` from the published database to the distribution database.
- [Distribution](https://learn.microsoft.com/en-us/sql/relational-databases/system-tables/msdistribution-history-transact-sql?view=sql-server-ver17):
  `current_delivery_latency` from distribution to Subscriber since the last entry.
- Snapshot and Merge: null. Neither duration nor delivery rate measures lag.

Both latency fields are already in milliseconds.
Each query has a 15-second timeout; at most 100 rows
per section per database and agent kind, four distribution databases, one latest
record per agent. Reads are not a transactionally consistent snapshot.