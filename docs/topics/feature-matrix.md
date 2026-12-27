# SqlServerDsc Porting Matrix

This matrix is the traceability contract for the complete 1.0.0 scope. It maps
upstream SqlServerDsc resource families to the intended `win_mssql` API.
Use [resource ownership](architecture.md#resource-ownership) to distinguish
formula policy from the extension API. A mapping does not imply DSC parity.
Inspect upstream implementation code, schemas, examples, and tests before
declaring each row complete. See the [pinned coverage ledger](../coverage/README.md),
[local native qualification](native-qualification.md) and [external lab gates](lab-gates.md).

| Upstream resource family | Planned Salt API | Status |
|---|---|---|
| SQL Server Audit | `win_mssql_audit` | [FILE and group specifications](audit.md); incremental edits require an existing disabled specification |
| Backup policies | `win_mssql_backup_policy`, `win_mssql_backup_schedule` | [Disabled Agent job and calendar](backup-policy.md); job execution and S3 pending |
| Fleet | `win_mssql.inventory/status/compliance` runner and returner | [Loader and controlled transport](fleet.md) |
| Orchestration | Formula, runner gates, reactor | [Render fixtures](examples.md); live fleet pending |
| SqlAG | `win_mssql_ag.present/absent/joined`, `win_mssql.ag_status` | [Initial implementation](always-on.md) |
| SqlAGDatabase | `win_mssql_ag_database.present/absent/joined`, `win_mssql_readiness.ag_database` | [AG membership](always-on.md); [local readiness](ag-readiness.md), two-node acceptance pending |
| SqlAGListener | `win_mssql_ag_listener.present/absent` | [Initial implementation](always-on.md) |
| SqlAGReplica | `win_mssql_ag_replica.present/absent` | [Initial implementation](always-on.md) |
| SqlAlwaysOnService | `win_mssql_always_on.managed`, `win_mssql.always_on` | [Initial implementation](always-on.md) |
| SqlWaitForAG | `win_mssql_ag.ready`, `win_mssql.wait_for_ag` | [Initial implementation](always-on.md) |
| SqlAgentAlert | `win_mssql_agent_alert.present/absent` | Initial implementation (severity and message ID) |
| SqlAgentFailsafe | `win_mssql_agent_failsafe.managed` | [Initial implementation](agent.md) |
| SqlAgentOperator | `win_mssql_agent_operator.present/absent` | Initial implementation |
| [SQL Agent email subscriptions](agent.md) | `win_mssql_agent_notification.email_present/email_absent` | Initial implementation (extension) |
| SQL Agent Jobs / Steps / Schedules | `win_mssql_agent_job.*`, `win_mssql_agent_schedule.*` | [Initial implementation](agent-jobs.md) (local jobs, T-SQL, bounded history, once, daily, weekly, monthly and sub-day schedules) |
| SqlAlias | `win_mssql_alias.present/absent` | [Initial implementation](instance-settings.md) |
| SqlConfiguration | `win_mssql_configuration.managed` | [Numeric options](configuration.md); temporary advanced flag cleanup and verification. The state reports restart needs instead of accepting `RestartService` or `RestartTimeout`. Serialize changes: RECONFIGURE is instance-wide. On failure check the target before retrying; manual_intervention_required refers to flag restoration only. |
| Local SQL facts | `win_mssql_facts` | [Scope and guards](facts.md) |
| New backup media | `win_mssql_media` | [Scope and guards](media.md) |
| Sizing preview | `win_mssql_sizing` | [Scope and guards](sizing.md) |
| Snapshots and isolation | `win_mssql_snapshot` | [Scope and guards](snapshots.md) |
| Database transitions | `win_mssql_database_state` | [Scope and guards](database-state.md) |
| Disabled FILE audit settings | `win_mssql_audit_options` | [Scope and guards](audit-options.md) |
| FCI owner preflight | `win_mssql_fci` | [Scope and guards](fci.md) |
| Signing principals and login language | `win_mssql_identity` | [Scope and guards](identity.md) |
| Scoped database settings | `win_mssql_database_options` | [Scope and guards](database-options.md) |
| Bound SQL markers | `win_mssql_script` | [Scope and guards](scripts.md) |
| Network inventory, plans and product firewall scope | `win_mssql_network` | [Scope and guards](network.md) |
| Report package review and edition lookup | `win_mssql_rs_package` | [Scope and guards](rs-package.md) |
| Portal discovery and binding addition/removal review | `win_mssql_rs_web` | [Scope and guards](rs-web.md) |
| Report catalog preflight | `win_mssql_rs_catalog` | [Scope and guards](rs-catalog.md) |
| Report key operation preflight | `win_mssql_rs_keys` | [Scope and guards](rs-keys.md) |
| Report identities and SMTP review | `win_mssql_rs_identity` | [Scope and guards](rs-identity.md) |
| Report diagnostics and aggregate execution counts | `win_mssql_rs_ops` | [Scope and guards](rs-ops.md) |
| AG routing review | `win_mssql_routing` | [Scope and guards](routing.md) |
| Storage | `win_mssql_storage.info/manage/managed` | [File and filegroup lifecycle](storage.md); SQL 2019 lab |
| SqlDatabase | `win_mssql_database.present/absent/managed`, `win_mssql.database_list`, `win_mssql.database_info` | Single-query inventory; engine-aware compatibility checks, creation preview and verified property updates. Collation is creation-only; partial failures do not drop databases. |
| SqlDatabaseDefaultLocation | `win_mssql_database_default_location.managed` | [Initial implementation](instance-settings.md) |
| SqlDatabaseMail | `win_mssql_database_mail.managed/absent` | [Initial implementation](instance-settings.md) |
| SqlDatabaseObjectPermission | `win_mssql_database_object_permission.managed` | [Initial implementation](permissions.md) |
| SqlDatabasePermission | `win_mssql_database_permission.managed` | [Initial implementation](permissions.md) |
| SqlDatabaseRole | `win_mssql_database_role.present/absent/member_present/member_absent` | [Explicit drift and membership](principals.md); SQL 2019 lab |
| SqlDatabaseUser | `win_mssql_database_user.present/absent`; `win_mssql_security.*` | [Explicit drift and membership](principals.md); SQL 2019 lab |
| SqlEndpoint | `win_mssql_endpoint.present/absent` | [Initial implementation](always-on.md) |
| SqlEndpointPermission | `win_mssql_endpoint_permission.present/absent` | [Initial implementation](permissions.md) |
| SqlLogin | `win_mssql_login.present/absent/enabled/disabled`; `win_mssql_security.*` | [Explicit drift and membership](principals.md); SQL 2019 lab |
| SqlMaxDop | `win_mssql_maxdop.managed` | Initial implementation |
| SqlMemory | `win_mssql_memory.managed` | Initial implementation |
| SqlPermission | `win_mssql_permission.managed` | [Initial implementation](permissions.md) |
| SqlProtocol | `win_mssql_protocol.managed` | Initial implementation |
| SqlProtocolTcpIp | `win_mssql_protocol_tcpip.managed` | Initial implementation |
| SqlRS | `win_mssql_reporting.managed/catalog_present` | [Initial implementation](distribution-reporting.md) (native web settings and fresh local catalog) |
| SqlRSSetup | `win_mssql_reporting.installed` | [Existing standalone SSRS/PBIRS installer](distribution-reporting.md) (Developer or Evaluation only). Not Database Engine setup. |
| SqlReplication | `win_mssql_replication.present/absent`, `win_mssql_replication.report` | [Initial implementation](distribution-reporting.md) (dedicated local distribution and local report; configured topology pending) |
| SqlRole | `win_mssql_role.present/absent/member_present/member_absent` | [Explicit drift and membership](principals.md); SQL 2019 lab |
| SqlScript | `win_mssql.execute` | [Restricted reads, confirmed writes and statement timeouts](query.md) |
| SqlScriptQuery | `win_mssql.query` | [Restricted reads, confirmed writes and statement timeouts](query.md) |
| SqlSecureConnection | `win_mssql_secure_connection.managed/absent` | [Host settings](windows-host.md); [certificate guards](host-tls.md), binding and restart pending |
| SqlServiceAccount | `win_mssql_service_account.managed` | [Initial implementation](windows-host.md) |
| ODBC profiles | `win_mssql` | [Local TLS and Pillar contract](security.md); synthetic SDB backend |
| Identity and rights | win_mssql.prerequisites | [Read-only scoped permission checks](security.md) |
| Local inventory | win_mssql grain / discover / inventory | [Local facts and live probes](#local-inventory) |
| SqlSetup | Separate formula: `pkg.installed` / `pkg.removed` | Database Engine setup is excluded by design, not a missing extension API. |
| Windows service status/control | `win_mssql_windows.service_status/service_control`, `win_mssql_service.running/stopped` | Explicit local controls. The formula owns restart approval and timing; configuration states do not call `service_control` to activate options. |
| SqlTraceFlag | `win_mssql_trace_flag.managed` | [Initial implementation](instance-settings.md) |
| SqlWindowsFirewall | `win_mssql_firewall.present/absent` | [Initial implementation](windows-host.md) |
| Backup file inventory | `win_mssql_restore.file_list` | [Read-only set metadata](restore.md); no verification or restore |
| Native restore chain | `win_mssql_restore.restore_chain` | [Disk preview and recovery](restore.md); STOPAT and S3 lab pending |
| Backup / Restore helpers | `win_mssql_backup.backup_database/restore_database/verify_backup/credential_*` | Initial implementation; [restore consent](#restore-consent) unit-tested |
| Native S3 connector | `win_mssql_backup.capabilities/create_s3_credential/backup_database/restore_database` | [Exact profile binding and explicit rotation](#sql-only-s3-credentials); supported-engine qualification pending |

## Completion rule

A row is complete only when execution/state APIs, version and edition
capability checks, permission requirements, documentation, unit tests, and
integration tests are present. A placeholder, TODO, or untested wrapper does
not count as implementation.


## Implemented beacons

| Beacon | Current coverage |
|---|---|
| `win_mssql_connection` | Local connectivity transitions |
| `win_mssql_backup` | [Per-database backup transitions](#backup-freshness-beacon) |
| `win_mssql_s3` | S3 backup recency from SQL Server `msdb` history only; no S3 API calls |
| `win_mssql_agent` | SQL Agent job failure transitions |

| `win_mssql_instance`, `win_mssql_database`, `win_mssql_storage`, `win_mssql_performance`, `win_mssql_blocking`, `win_mssql_transaction_log` | [Local operational checks](monitoring.md) |
| `win_mssql_ag`, `win_mssql_replication`, `win_mssql_endpoint`, `win_mssql_security`, `win_mssql_audit` | [Local health checks](monitoring.md); permission, incident and recovery fixtures; configured AG and replication not yet qualified |

## Restore consent

Migration: every `win_mssql_backup.restore_database` call now requires
`confirm: true`. This runs immediately; do not use it as a preview. Use an
unused target and a backup with non-conflicting file paths. Example Salt
`module.run` arguments for a one-time restore, not a recurring highstate:

```yaml
restore_lab_once:
  module.run:
    - win_mssql_backup.restore_database:
      - name: LabCopy
      - source: 'C:/Backups/LabCopy.bak'
      - confirm: true
      - replace: false
      - no_recovery: false
      - checksum: true
```

Use unquoted booleans. Omitting `replace` also leaves overwrite off.
Only a full restore with both `confirm: true` and `replace: true` emits
`WITH REPLACE`, which can overwrite existing data. Differential and log
restores reject replacement. These guards are unit-tested with captured SQL,
not proof of a successful recovery.

## SQL-only S3 credentials

Use protected Pillar `win_mssql:s3:credentials:lab` with `endpoint` (host or
host:port), `bucket`, `access_key_id` and `secret_key_id`. Supply resolved
values, not secret references or CLI secrets. For endpoint `store.invalid`
and bucket `lab`, use the exact name `s3://store.invalid/lab` with
`win_mssql_backup.credential_present` and `profile: lab`. Requires a supported
SQL Server 2022+ instance. No external API is called. Existing secrets are
not compared or changed. For deliberate rotation, serialize administration,
update protected Pillar and explicitly run once (immediate, no preview):

```bash
salt 'sql-lab' win_mssql_backup.rotate_s3_credential profile=lab name=s3://store.invalid/lab confirm=True
```

This issues ALTER CREDENTIAL, never drop/create. SQL exposes only metadata;
readback cannot prove key validity. Do not retry an uncertain write blindly.

## Backup freshness beacon

`win_mssql.backup_freshness` returns one row per visible user database
(SQL Server 2017+). The beacon no longer uses a global history window.
System databases (IDs 1–4) and snapshots are excluded. Grant visibility of
recovery metadata and msdb history. Only completed, non-damaged, non-copy-only
full and log sets for the current name and database GUID count. Renaming a
database starts a new monitoring scope. Local SQL clock ages are in seconds;
only ages strictly above `full_max_age` (86400) or `log_max_age` (1800) are
stale. SIMPLE skips log checks; switching to SIMPLE clears an existing log
incident with reason `not_applicable`. FULL and BULK_LOGGED require both.

Tag suffixes are `INSTANCE/DATABASE/full|log/missing|stale|healthy`,
`INSTANCE/DATABASE/database/unavailable|healthy` for offline, unknown or
explicitly requested but invisible databases, and
`INSTANCE/SCOPE/history/unavailable|healthy` for query failures (`*` for
all databases, otherwise the configured `database_name`). Use the exact
catalog spelling when filtering. Unavailability suspends age checks without
clearing them. Only transitions emit; initial healthy states are silent.
Set `emit_recovery: false` to suppress healthy transitions. A healthy age
does not verify the backup media or prove restore readiness.

## Local inventory

`grains.get win_mssql` provides registry identities, setup version/build,
edition, installed feature tokens, local service state, enabled protocols,
TCP IPAll settings and system DLL file versions for Microsoft ODBC 17/18.
These are configured endpoints, not connectivity checks. The grain never
opens SQL connections or enumerates databases. Its process-local snapshot
expires after 60 seconds; Salt still controls when grains are collected.
Refresh grains after expiry or use `salt-call --local win_mssql.discover`
for an immediate uncached local snapshot. `win_mssql.inventory` also probes
live SQL metadata; live values supersede setup values when available.

`installed: false` means no registered instance; `null` with `status:
unavailable` means discovery failed. Missing optional facts are null.
`driver_status` describes supported Microsoft drivers, not legacy entries.
A failed SQL probe retains local facts with `probe_status: unavailable`.
`s3_status` is supported, unsupported or unknown from version and edition;
unknown never authorizes S3. The backup provider checks live metadata and
returns unavailable if it cannot be read. Capability is not proof of access.

### Report service controls and qualification boundaries

- [Local service actions](rs-ops.md) and [catalog timeouts](rs-catalog.md)
  have provider-double tests, not installed-product certification. The web
  service is separate from the Windows service; restart is an explicit action.
- [Certificate replacement](rs-web.md) is a plan only. A matching thumbprint
  alone does not establish HTTP.sys ownership or a successful handshake.
- [Restore](restore.md) checks data checkpoints, offset stability and destination
  history. [Environment reports](native-qualification.md) distinguish missing
  SQL versions from evidence for the installed build.

### Configuration changes and evidence

[Per-IP settings](network.md) require the exact SQL instance and address;
registry readback does not establish a listening port. [Unattended account
removal](rs-identity.md) is not account creation. [Offline media preflight](rs-package.md)
never runs setup. [Packaging checks](packaging.md) describe an example rather
than an active hosted job. [Monitoring](monitoring.md) distinguishes invalid
health samples from genuine recovery.

### Read-only assessments and safeguards

[Key retirement](rs-retirement.md) never deletes keys or encrypted data.
[Local HTTP checks](rs-ops.md) do not test authenticated access.
[Peer evidence](ag-readiness.md) and [FCI preflight](fci.md) do not authorize
failover or a restart. [Replication management](distribution-reporting.md)
rejects unverifiable Distributor links and inconsistent ownership evidence.
The ledger counts related inspections as partial, not production coverage.

### Native evidence limits

[Pipe and TCP keepalive](network.md) changes are configuration only.
[Host identity and certificate checks](host-tls.md) separate registry evidence
from effective TLS. [STOPAT preview](restore.md) reports missing media fields
instead of guessing on older builds. The [stopped-service lane](native-qualification.md)
requires an already stopped service; it cannot stop a live engine.

### Release evidence

The [offline gate](release-status.md) distinguishes partial behavior from
qualified coverage. [Report key backup assessment](rs-backup.md) does not
export key material. [AG readiness](ag-readiness.md) distinguishes a disabled
feature from a failed read. [Replication diagnostics](distribution-reporting.md)
classify missing components during a probe, not arbitrary procedure failures.

### Reconciliation and ownership

[Configuration](configuration.md) checks pending changes before RECONFIGURE.
[Sizing](sizing.md) is read-only and accounts for asymmetric NUMA and stack
reserves. [Agent](agent-jobs.md) and [scheduled backups](backup-policy.md)
check related owners and schedules. [Principal reconciliation](principals.md)
requires complete identity evidence and exclusive administration.

### Catalog identity and verification

[Permissions](permissions.md), [audits](audit.md), [storage](storage.md) and [Database Mail](database-mail.md) check catalog identity before changes. [Scripts](scripts.md) reject ambiguous results. Exclusive administration is still required.
