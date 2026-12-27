# Migrating from SqlServerDsc

Migrate one resource at a time, not an entire MOF. The extension does not
run DSC, import a configuration or assume ownership of existing resources.
Use the [porting matrix](feature-matrix.md) for intent and the
[support matrix](support.md) for tested behavior. Resource names that look
similar do not establish parity.

## Choose the target and owner

1. Inventory the current DSC resources, credentials by reference, dependencies,
   scheduled enforcement and actual SQL settings. Save the prior configuration,
   recovery media and a rollback plan. Do not copy secrets into SLS or grains.
2. Map `ServerName` to **one verified Minion ID**, not a connection parameter.
   Map `InstanceName` to `instance_name` where accepted (`MSSQLSERVER` for
   the default). Some host states use the instance as `name`. For two local
   instances use separate state IDs. Replica URLs do not redirect ODBC.
3. Replace DSC impersonation with the intended Minion process identity or
   explicit per-instance SQL authentication. Resolve credentials in protected
   Pillar, not in an SLS. A literal `sdb://` connection value fails; the
   extension does not query SDB. Compare the effective
   login and Windows token using [permission preflight](security.md).
4. Review the Salt preview against the saved configuration. Suspend competing
   enforcement before handover. Use `require` for local dependencies and
   separate stages for cross-node work. A preview cannot create missing
   dependencies. Verify each stage and a no-op repeat before proceeding.
   If it fails, stop Salt enforcement, reconcile actual changes and restore
   the agreed baseline before re-enabling DSC. Never run both writers.

## Two translations

The upstream [SqlDatabase example](https://github.com/dsccommunity/SqlServerDsc/blob/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/source/Examples/Resources/SqlDatabase/1-CreateDatabase.ps1) uses `Ensure = 'Present'`,
`InstanceName = 'DSC'`, `Name = 'Fabrikam'` and `CompatibilityLevel = 'Version130'`.
Translate the enum to an integer, not a string or the engine major version:

```yaml
fabrikam_database:
  win_mssql_database.present:
    - name: Fabrikam
    - instance_name: DSC
    - compatibility_level: 130
```

`RecoveryModel` maps to `recovery_model`, `OwnerName` to `owner`. Omit
unmanaged properties. Unlike the full [upstream class](https://github.com/dsccommunity/SqlServerDsc/blob/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/source/Classes/020.SqlDatabase.ps1), this state
does not model `CatalogCollation` or `IsLedger`. `collation` is creation-only;
existing drift fails rather than rebuilding the database. `managed` aliases
`present`. Creation and later changes can commit separately. Never translate
`Ensure = 'Absent'` automatically: `absent` needs separate review and literal
`allow_drop: true` for a present database.

The [SqlConfiguration schema](https://github.com/dsccommunity/SqlServerDsc/blob/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/source/DSCResources/DSC_SqlConfiguration/DSC_SqlConfiguration.schema.mof) maps `OptionName` and `OptionValue` to
`name` and `value`. For example, a requested `cost threshold for parallelism`
of 25 would become the following separate SLS. This is not a tuning recommendation.

```yaml
fabrikam_threshold:
  win_mssql_configuration.managed:
    - name: cost threshold for parallelism
    - instance_name: DSC
    - value: 25
```

Do not translate `RestartService` or `RestartTimeout` into automatic restarts.
Review configured and active values and plan maintenance separately. Preview
only against approved targets, following the [runbook](operations.md).

## Differences to resolve before cutover

| DSC intent | Salt boundary at this revision |
| --- | --- |
| SqlSetup, remote nodes | No engine install, upgrade, patch, repair or uninstall; no remote SQL or PowerShell Remoting. Provision hosts separately. |
| SqlLogin, SqlDatabaseUser, SqlRole, SqlDatabaseRole | [Principal states](principals.md) reconcile explicit login defaults and SQL policy, user mappings, schema, role ownership and direct membership. Omitted properties stay unmanaged on existing objects. Enabling a login is separate. A password profile is for creation, not rotation. Review `allow_remap`, `allow_remove` and `allow_drop` separately. |
| SqlPermission and related scopes | [Direct rows](permissions.md), not effective rights. Additive by default. Exact replacement requires all three lists and `allow_revoke: true`; delegation changes may need `allow_cascade: true`. Review downstream effects separately. |
| SqlScriptQuery, SqlScript | [Bound script markers](scripts.md) support a limited Get/Test/Set contract, not arbitrary batches. For [SQL calls](query.md), `win_mssql.query` accepts a restricted SELECT under `saltext_mssql_reader` in the exact database. Provision that user and scoped rights first. Never substitute `win_mssql.execute` on refusal: it runs immediately as the connection login with `confirm=True`. |
| SqlAlwaysOnService, SqlAG, SqlWaitForAG | [Stage by current role](always-on.md). Visibility and role checks do not prove synchronization. No automatic failover, database copy or cluster provisioning. |
| SqlReplication, SqlRS, SqlRSSetup | [Dedicated local distribution and standalone reporting](distribution-reporting.md) only. No subscription reconciliation, shared Distributor, report scale-out or adoption of existing catalogs. |
| Files and filegroups | [Storage](storage.md) is a separate state on an existing database. Map logical names to local paths and explicit sizes. No shrink, rename or relocation. Omission does not delete files. |
| Backup and Agent | Use [dedicated Agent policies](backup-policy.md), not Task Scheduler. Keep [restore chains](restore.md) out of highstate. Plan a new name, explicit media order and a new path per logical file. No overwrite or automatic resume. |

## Public loader reference

These names describe the source alongside this guide. They are not a
claim that every loader was exercised. Use `sys.list_functions`, `sys.argspec`
and `sys.state_doc` on the installed Minion to check functions and arguments.
Do not infer Salt names from `_mod` filenames. In SLS use one dot,
for example `win_mssql_agent_job.step_present`, not a nested function path.

| Area | Execution modules | State modules |
| --- | --- | --- |
| Inventory, databases and [SQL calls](query.md) | `win_mssql` | `win_mssql_database` |
| [Local SQL facts](facts.md) | `win_mssql_facts` | - |
| [New backup media](media.md) | `win_mssql_media` | - |
| [Sizing preview](sizing.md) | `win_mssql_sizing` | - |
| [Snapshots and isolation](snapshots.md) | `win_mssql_snapshot` | `win_mssql_snapshot` |
| [Database transitions](database-state.md) | `win_mssql_database_state` | `win_mssql_database_state` |
| [Disabled FILE audit settings](audit-options.md) | `win_mssql_audit_options` | `win_mssql_audit_options` |
| [FCI owner preflight](fci.md) | `win_mssql_fci` | - |
| [Signing principals and login language](identity.md) | `win_mssql_identity` | `win_mssql_identity` |
| [Scoped database settings](database-options.md) | `win_mssql_database_options` | `win_mssql_database_options` |
| [Bound SQL markers](scripts.md) | `win_mssql_script` | `win_mssql_script` |
| [Network inventory and plans](network.md) | `win_mssql_network` | - |
| [Report package review](rs-package.md) | `win_mssql_rs_package` | - |
| [Report URL and binding review](rs-web.md) | `win_mssql_rs_web` | - |
| [Report catalog preflight](rs-catalog.md) | `win_mssql_rs_catalog` | - |
| [Report key operation preflight](rs-keys.md) | `win_mssql_rs_keys` | - |
| [Report identities and SMTP review](rs-identity.md) | `win_mssql_rs_identity` | - |
| [Report diagnostics](rs-ops.md) | `win_mssql_rs_ops` | - |
| [AG routing review](routing.md) | `win_mssql_routing` | - |
| [Files and filegroups](storage.md) | `win_mssql_storage` | `win_mssql_storage` |
| [Options](configuration.md) | `win_mssql_configuration` | `win_mssql_configuration`, `win_mssql_memory`, `win_mssql_maxdop` |
| [Instance settings](instance-settings.md) | `win_mssql_instance`, `win_mssql_database_mail` | `win_mssql_alias`, `win_mssql_database_default_location`, `win_mssql_trace_flag`, `win_mssql_database_mail` |
| [Windows](windows-host.md) | `win_mssql_host`, `win_mssql_windows` | `win_mssql_firewall`, `win_mssql_secure_connection`, `win_mssql_service_account`, `win_mssql_protocol`, `win_mssql_protocol_tcpip`, `win_mssql_service` |
| [Principals](principals.md) | `win_mssql_security` | `win_mssql_login`, `win_mssql_role`, `win_mssql_database_role`, `win_mssql_database_user` |
| Permissions | `win_mssql_permission` | `win_mssql_permission`, `win_mssql_database_permission`, `win_mssql_database_object_permission`, `win_mssql_endpoint_permission` |
| [Audit](audit.md) | `win_mssql_audit` | `win_mssql_audit` |
| [Agent](agent-jobs.md) | `win_mssql_agent` | `win_mssql_agent_job`, `win_mssql_agent_schedule`, `win_mssql_agent_operator`, `win_mssql_agent_alert`, `win_mssql_agent_notification`, `win_mssql_agent_failsafe` |
| [Restore chains](restore.md) | `win_mssql_restore` | None (one-shot action) |
| [Backup](backup-policy.md) | `win_mssql_backup`, `win_mssql_backup_policy` | `win_mssql_backup`, `win_mssql_backup_policy`, `win_mssql_backup_schedule` |
| Availability | `win_mssql`, `win_mssql_ha` | `win_mssql_always_on`, `win_mssql_endpoint`, `win_mssql_ag`, `win_mssql_ag_database`, `win_mssql_ag_replica`, `win_mssql_ag_listener` |
| Distribution and reporting | `win_mssql_replication`, `win_mssql_reporting` | `win_mssql_replication`, `win_mssql_reporting` |

**Beacons** ([monitoring](monitoring.md)): `win_mssql_connection`,
`win_mssql_agent`, `win_mssql_backup`, `win_mssql_s3`, `win_mssql_instance`,
`win_mssql_database`, `win_mssql_storage`, `win_mssql_performance`,
`win_mssql_blocking`, `win_mssql_transaction_log`, `win_mssql_ag`,
`win_mssql_replication`, `win_mssql_endpoint`, `win_mssql_security`,
`win_mssql_audit`.

**Grain:** `win_mssql` (local facts, not live SQL).
**Master runner:** `win_mssql` (`inventory`, `status`, `compliance`).
**Minion returner:** local JSONL summary. The module declares `win_mssql`,
but the [installed loader checks](loader-checks.md) record `win_mssql_mod.returner`.
Check the loaded key and a harmless return on your exact Salt build before
using `--return`. The configuration key is `win_mssql.returner.path`.

The runner's
`inventory` dispatches the Minion execution function of the same name;
see [fleet results](fleet.md). [Reactor examples](examples.md) use Salt's
standard Reactor, not a new loader.
