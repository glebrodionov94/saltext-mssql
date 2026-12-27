# Operations and recovery runbook

Start with the [support matrix](support.md). The following are operator
procedures, not claims that each scenario passed. Use an approved test host,
one owner and a maintenance window for disruptive changes. Keep raw SQL,
identity reports, connection errors and Salt job data private.

## Before any write

1. Pin the Minion ID, local instance, build, edition, object identity and
   intended change. Record baseline values, active sessions, dependencies,
   backups, free space and the recovery owner. Stop on missing or ambiguous
   information. Restrict who can supply SLS, Pillar overrides and SQL text.
2. Use `state.show_sls` on reviewed, secret-free input, then `state.apply`
   with `test=True` and `--retcode-passthrough`. Rendering and preview may
   perform reads. `--local` changes file sourcing, **not** which SQL Server
   is affected. Direct execution functions have no general dry-run guarantee.
3. Require the exact planned changes (`result: null` for a change) or a
   verified no-op (`true` and empty `changes`). Check independently that
   preview left the target unchanged. Stop on a missing return, failure,
   unexpected diff or nonzero exit. With separate approval, apply once.
4. Read back through SQL catalogs or the native Windows provider. Only after
   verified success, preview and repeat the same **declarative state**;
   expect `true` and empty changes. Never repeat a one-shot action this way.
   On timeout or partial failure, freeze retries, compare actual state to
   the baseline and plan only the remaining work. A failed call may have
   committed. Restore from the saved baseline only after reviewing dependencies.

For the quickstart database, compare name, database ID, creation time,
`state_desc` and `compatibility_level` in `sys.databases`. Expect ONLINE and
the requested level after creation. Remove only a confirmed disposable
fixture, in a separate `win_mssql_database.absent` state with explicit
`allow_drop: true`. Preview first, verify the same identity, obtain approval,
apply once and confirm absence. Never drop by prefix or as automatic rollback.

## SQL access and instance settings

- **Loader or driver missing:** check the wheel in Salt's own Python, its
  `pyodbc` import and visible Microsoft drivers. Compare `win_mssql.discover`
  with the registry and local services. The `win_mssql` grain caches local
  facts for 60 seconds per process; neither discovery nor a configured port
  proves connectivity. A failed read is not proof of absence.
- **Discovery works but inventory fails:** inspect each `probe_status`,
  `server_info` and `error`. Check instance spelling, running engine, local
  protocols, certificate chain and names, then the effective login. Keep
  encryption and certificate validation on. Never turn a lab trust exception
  into a fleet default. Do not start a service to diagnose an unrelated failure.
- **Access denied or incomplete inventory:** run `win_mssql.prerequisites`
  through the actual Minion with `instance_name` and, for backup, an existing
  `database_name`. Inspect `requirements` for `missing` and `unknown`. A
  successful query does not grant rights. Compare process token, configured
  Minion and engine accounts, original and effective SQL logins. Check
  service file ACLs independently. Use [scoped grants](security.md), not a
  blanket sysadmin grant. Hidden rows need not mean missing objects.
- **Connection profile rejected:** resolve SQL credentials when compiling
  [protected Pillar](security.md#resolve-once-when-compiling-pillar). The
  adapter rejects an unresolved `sdb:` reference and does not retry failed
  SQL logins as Windows. Check the target's Pillar assignment and refresh it
  after rotation. Never print the credentials. Sanitized adapter errors do
  not protect job arguments, query results, ODBC tracing or third-party logs.
  If a secret escaped, restrict access, notify security privately and rotate
  it through the owner. Do not post raw diagnostics.
- **Custom read refused:** check the [query contract](query.md), exact database,
  `saltext_mssql_reader` user without login, caller's `IMPERSONATE` and direct
  SELECT grants. Review role membership, ownership and `public` grants rather
  than broadening access. Do not retry via `execute`: it runs as the login in
  autocommit mode with literal `confirm=True`. For both calls set `timeout`
  for login and `statement_timeout` per ODBC statement. Neither limits the
  whole Salt job. Timeout or cancellation does not prove rollback.
- **Configuration mismatch:** serialize [option changes](configuration.md).
  `RECONFIGURE` can activate other pending settings. Compare `value` and
  `value_in_use` for the target and `show advanced options` before and after.
  `manual_intervention_required` concerns flag recovery, not target rollback.
  Restore an unexpected flag only after checking pending settings. Dynamic
  normalization alone does not require a restart. For [service or TLS changes](windows-host.md),
  verify certificate private-key access for the intended identity, keep the
  previous binding and credential available securely and plan any restart
  separately. Test actual access after activation; roll back under change control.

## Principal and storage drift

- **Principals:** stage login, user and role changes separately. Compare the
  login's default database, policy and enabled status, then user SID, schema,
  role owner and direct memberships. A repeat does not rotate a SQL password.
  Before remapping a user or changing a role owner, save permissions and
  review dependent access. Afterward verify [direct grants](permissions.md)
  and test effective access separately. Inspect [principal changes](principals.md)
  on failure; never drop and recreate as a repair.
- **Storage:** compare `win_mssql_storage.info` with `sys.database_files` and
  `sys.filegroups` in the same database. Check KiB versus MiB, fixed versus
  percentage growth, free space and the engine's directory ACLs. If a file
  outgrew the requested `size`, review the target or omit it; the state does
  not shrink files. After an interrupted [storage change](storage.md), check
  `changes` and re-read the catalogs before another preview. File removal
  needs `allow_remove: true` and may delete the physical file. Verify backups,
  remove eligible files first and handle empty groups in a separate apply.

## Backup verification and restore

1. Confirm database identity, recovery model, desired recovery point and
   current replica role. Verify the engine account can write a new, unique,
   drive-qualified file and read it back. Existing media can accumulate
   backup sets. A one-off `win_mssql_backup.backup_database` runs immediately;
   for an isolated full copy use `copy_only=True`, `checksum=True` and a
   finite `timeout` in seconds. Zero is not a deadline. Do not use that copy
   to establish a differential base.
2. Match `msdb.dbo.backupset` and `backupmediafamily` by media set, database,
   type, completion time, checksum, copy-only flag and path. Check size and
   identity. For that single-set file, require both `result` and `verified`
   from `win_mssql_backup.verify_backup` with `checksum=True` and a finite
   timeout. On failure retain the media, check access, capacity and SQL errors,
   and locate another verified copy. Never overwrite the last known good set.
3. `RESTORE VERIFYONLY` does not prove recovery. Independently validate the
   full base, differential base if used, log sequence, recovery fork, target
   time, keys, file list and free space. Stop on gaps or collisions. Test on
   an isolated target with an unused name **and** unused physical paths.
4. Choose **one** restore procedure below. Never mix the chain planner and
   individual restore commands for the same recovery.
5. After final recovery check `msdb.dbo.restorehistory`, ONLINE status,
   `DBCC CHECKDB` and application data at the expected recovery point. For a
   point-in-time drill verify markers committed before and after the target:
   only the first should be present. Keep recovery media until sign-off.
   [Freshness](feature-matrix.md#backup-freshness-beacon) uses SQL history,
   not media reads. Copy-only backups do not clear a missing regular full;
   SIMPLE databases do not need a log freshness check.

### New database from an ordered chain

Use [win_mssql_restore.restore_chain](restore.md) with `test=True`. Specify
`source_database`, a different destination `name`, ordered `media` with
positions and an explicit `move` path for **every** logical file. Require
`result: true`, `phase: preview`, the expected `plan` and all steps in
`verified_media`. Preview reads media and checks paths, but reserves nothing.
For `stop_at` require SQL Server 2022+ and qualifying log headers, not just
a backup finish time. Do not infer this support from a 2019 disk restore.

Only after approval, with exclusive access to the target and unchanged media,
use `test=False` and `confirm=True` together. The call repeats preflight and
executes the chain, including final recovery. Require `phase: complete` and
`recovered: true` before step 5. On interruption preserve media, examine
`phase`, `step`, `completed_steps`, `last_verified_step`, restore history,
files and database identity. A failed call may leave the target RESTORING.
There is no automatic resume or cleanup. Never replay a possibly committed step.

### Individual restore commands

`win_mssql_backup.restore_database` runs immediately. Require literal
`confirm=True` for each step; keep `replace=False`. Use real booleans, not
strings. Only a full restore accepts `replace=True`; this can destroy existing
data. Differential and log restores reject it. There is no `move` mapping here.
A log `stop_at` alone does not validate a chain. Leave intermediate stages
unrecovered (`no_recovery=True`) only under a reviewed plan. If interrupted,
inspect `restorehistory` and database state before deciding how to resume.
Never replay a possibly committed restore.

## Native S3 refusal or failure

Check `win_mssql_backup.capabilities` on the selected instance. Require
`result: true`, `s3_status: supported` and `s3_backup_supported: true`;
unknown, unavailable or unsupported means stop. SQL Server before 2022 and
Express cannot use this connector. Even a positive gate does not verify keys.
Check [connector limits](installation.md), endpoint TLS trust, existing bucket,
object rights and the exact `s3://host[:port]/bucket` credential name against
`win_mssql:s3:credentials:<profile>`. Identity must be `S3 Access Key`.
Metadata cannot prove secret validity. Existing credentials are not silently
rotated; `rotate_s3_credential` requires deliberate confirmation. Check actual
state before any retry. Do not fall back to external uploaders. Provisioning,
retention and object cleanup belong to the storage owner. An `msdb` history
row does not establish that an object is still readable.

## Audit gaps

Compare `win_mssql_audit.inventory` by instance, scope, database and exact
name. Check audit GUID, specification bindings, action groups, enabled flags,
`sys.dm_server_audit_status`, disk capacity and engine write rights. STARTED
is not proof of delivery: verify an authorized test event in the destination.
Preserve files and record any collection gap. After partial DDL inspect
`changes.completed` and re-read inventory. Restore the approved FILE target
before enabling dependent specifications. Disabling or rebinding can interrupt
other consumers and needs `allow_change: true`. Never remove the parent to
repair a specification. See [audit dependencies](audit.md).

## Agent job missed or failed

Check edition, Agent service, Agent XPs, job owner, step rights, job and
calendar enablement, attachment and host time zone. Inspect
`win_mssql_agent.job_history` with the actual Windows `server_timezone`;
step zero is the summary. Check retries and active jobs before any manual
run. Empty history is not success. Compare [schedule](agent-jobs.md) and
[notification](agent.md) settings independently. For a [backup policy](backup-policy.md),
verify the generated file as above. Do not edit a shared schedule to fix one
job, substitute Task Scheduler or rerun a possibly active backup.

## Always On and failover

Pause orchestration on timeout, role change or missing Minion. Confirm WSFC
quorum, DNS, endpoint connectivity and CONNECT grants, then inspect
`win_mssql.always_on` and `win_mssql.ag_status` locally on every replica.
Verify configured versus active settings, a single current primary, expected
membership, database synchronization and listener access independently.
`win_mssql_ag.ready` is not a data health check. Rebuild the role map and
resume only the missing [stages](always-on.md). Escalate ambiguous roles to
the cluster owner; never force failover, remove a replica or reseed on timeout.

### WSFC GO-NO-GO

**GO означает только переход к следующей проверке без записи.** Сначала
сверьте состав узлов, кворум и роли с администратором WSFC. Первичная реплика
[AG](routing.md) и владелец ресурса [FCI](fci.md) — разные признаки.
Проверяйте их отдельно; ни один из них не даёт разрешения на изменение.

| Проверка | GO | NO-GO и действие оператора |
| --- | --- | --- |
| AG: `info` на каждой реплике | `result: true`, `exists: true`, одна `PRIMARY`, остальные ожидаемые `SECONDARY`; каталог совпадает | `disabled`, `absent`, ошибка или неполный состав: проверить экземпляр, права, HADR и роли; не создавать группу по отсутствию локальной записи. |
| AG: `plan` на первичной | `matched` для текущих значений, ожидаемый `drift` для контрольного отличия; повтор и каталог стабильны | Ошибка или неожиданная разница: проверить приоритеты, URL и режимы подключений всех целей. Не применять план как SQL. |
| AG: клиент через слушатель | Новое соединение попало в нужную базу на ожидаемой реплике | Неожиданная цель или тайм-аут: сверить роли, DNS, порты, TLS и параметры клиента. Не переключать группу. |
| FCI: `owner` на паре узлов | Оба `result: true`, ровно один `is_local_owner: true`, WSFC подтверждает владельца | `null`, смена роли или расхождение: проверить реестр, доступ к WSFC и состояние группы; неизвестный узел не считать пассивным. |
| FCI: `service_preflight` | У владельца `result: true` и `running`; у пассивного ожидаемый отказ с `is_local_owner: false` | Неизвестный владелец, ошибка SCM или неподтверждённая служба: остановиться, передать администратору. `control_supported: false` даже при успехе. |

При смене роли или потере ответа прекратите серию. После стабилизации заново
снимите данные на всех узлах, не объединяйте результаты разных интервалов.
Запишите время UTC, хеш wheel, сборку и редакцию SQL Server, для AG — драйвер
и режим TLS, условные метки узлов, роли до/после, ожидаемый и фактический
результат. Различайте успех, ожидаемый отказ, ошибку и пропуск. Не публикуйте
имена машин, URL маршрутов, строки соединений или журналы. Успешная сверка
не подтверждает переключение, восстановление или управление службой.

## Replication and reporting

- **Replication:** inspect `win_mssql_replication.report` and
  `win_mssql_replication.info`. Distinguish missing components, unreadable
  metadata and a genuinely absent topology. Check local Distributor and
  Publisher registration, distribution database, agent jobs, snapshot ACLs,
  history age and delivery latency. A stale sample is not zero lag. Native
  procedures can commit independently: inspect completed steps and plan from
  current metadata. Do not call `absent` as rollback; it can drop the
  distribution database and files.
- **SSRS / PBIRS:** check the intended product, signed media and digest,
  pending reboot, service identity and unique local WMI provider. Inspect
  `win_mssql_reporting.info` with `configuration=True`. Preserve encryption
  keys, both catalog databases, URL reservations and certificate bindings.
  After partial setup compare completed steps with actual catalog and binding
  state. Never overwrite an existing catalog or rerun setup blindly. Recover
  with the report owner. After an approved restart verify initialization,
  TLS, portal and an actual report. See [distribution and reporting](distribution-reporting.md).

## Missing events or fleet results

Review [beacon thresholds](monitoring.md), filters, visibility and prior
transitions. Silence is not a health check. For [fleet calls](fleet.md),
compare explicit Minion IDs with returned outcomes. Missing, timed-out or
failed responses block dependent stages. Preserve sanitized timestamps and
correlation IDs; the JSONL summary does not sanitize Salt's own cache.
