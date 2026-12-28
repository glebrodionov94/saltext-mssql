# Local database lifecycle

Use `win_mssql_database.list`, `info` and `exists` for discovery. The original
`win_mssql.database_list` and `win_mssql.database_info` remain available.
The list is limited to visible databases. Use the exact catalog spelling.
Only `result: true` with `exists: false` means verified absence. To prove
absence even for offline databases, the login needs ALTER ANY DATABASE or
CREATE DATABASE in master. Restrict access to detailed paths and owner names.

## Inventory in one SQL statement

```bash
salt-call --local win_mssql_database.list include_system=False include_size=True
salt-call --local win_mssql_database.list include_files=True include_size=True include_options=True include_backup=True
salt-call --local win_mssql_database.info master include_size=True include_options=True include_backup=True
```

Compare `items[]` with `item` using the same switches. `info` includes
files by default in `item.state.files`; absence gives `item: null`. Each item has
`id.name`, `scope.instance_name`, `settings` and observed `state`. On `list`,
`include_files` overrides `detailed` (default false). `include_system=False`
excludes IDs 1 through 4. Each call issues one SELECT, not one per database.
The following `state` sections are omitted by default:

- `options`: auto close/shrink, automatic statistics settings, read committed
  snapshot, snapshot isolation state and page verification.
- `size`: `data_mb`, `log_mb`, `total_mb` in MiB from visible ROWS and LOG
  files in `sys.master_files`. These are allocated sizes, not used space;
  tempdb reports startup sizes. Missing either file class yields null.
- `backup`: `full_finish`, `differential_finish`, `log_finish` in server local
  time from local `msdb.dbo.backupset` grouped by database GUID, excluding
  snapshot, copy-only and damaged backups. Null timestamps mean no matching
  retained history; null section means no visible GUID. This is not a recovery
  guarantee. Reading history requires permissions and may scan a large table;
  query failures return `result: false`, never a partial list.

## Reusable settings and operation results

For the same instance and exact name, pass the nonempty `item.settings`
(or `items[i].settings`) as the `settings` argument to `alter(test=True)` or
`present`. It excludes SQL IDs, paths and unavailable values. `collation`
is a creation value and an assertion on existing databases, not an instruction
to rebuild. Use an integer for `compatibility_level`, not a quoted number.
Choose either lifecycle or database options as its sole owner in Pillar.

For ALTER and DROP, both preview and apply require a visible `database_guid`.
The DDL batch takes the exclusive session application lock
`saltext.mssql.lifecycle` in master (public principal, no wait), then checks
exact name, database ID, creation time and GUID. Other administrators must
honor that same lock or use an exclusive maintenance window. This does not
lock out unrelated DDL, protect an entire multi-step plan or make it atomic.

Database, options, storage, snapshot, database-state and TempDB mutations
report `mode` (`preview`, `apply`, or `invalid` for an invalid test flag),
`phase` and `uncertain`. A matching request returns `noop`; a change plan
returns `preview`; a verified apply returns `complete`. A failure at `write`
or `verify` may leave effects. When `uncertain` is true, inspect the target
before any retry, even if `changes` is empty. Earlier verified steps can remain
in `changes`. The one-shot copy retains detailed phases, including `recheck`
for the second source check before reserving temporary media. Restrict Salt
job-cache access: a failed copy can report the path of retained media.

Execution returns boolean `result` and a `status`: `planned` puts the proposed
old/new delta in `plan` with empty `changes`; `noop` has no delta; `applied`
reports verified `changes`. Failures (`failed`, `partial`, `uncertain`) include
`error.code`, `error.stage`, `error.message` and `error.retryable`. A verified
prefix can accompany an uncertain last step. Creation, copy and removal use
`database: {old: null, new: ERP}` or its reverse; on creation, model defaults
can satisfy planned settings without extra ALTERs. A copy is never reconciled.

## Managing a database

```yaml
manage_erp:
  win_mssql_database.present:
    - name: ERP
    - instance_name: MSSQLSERVER
    - settings:
        recovery_model: FULL
        compatibility_level: 150
```

Preview with `state.apply databases test=True` before applying `databases.sls`.
Repeat to check empty changes. `present` and `managed` create if missing;
`create` never alters an existing database; `alter` never creates one.
Omitted properties are preserved. Omit `settings` or use `{}` for presence only; nulls and unknown keys are rejected. Collation is creation-only. Preview is a
plan, not proof that SQL accepts a collation, owner or privileges. Set only
levels supported by the target. A recovery model change can break a log backup
chain; review backup requirements separately. Use [database options](database-options.md)
for statistics, page verification and scoped settings.

```bash
salt-call --local win_mssql_database.list detailed=True
salt-call --local win_mssql_database.info ERP include_files=False
salt-call --local win_mssql_database.exists ERP
salt-call --local win_mssql_database.create ERP settings='{"recovery_model":"FULL"}' test=True
salt-call --local win_mssql_database.alter ERP settings='{"compatibility_level":150}' test=True
salt-call --local win_mssql_database.drop ERP allow_drop=True test=True
```

Replace `test=True` with `confirm=True` to apply an execution request.
State previews return `result: null` for a planned change. For retirement use a separate
`win_mssql_database.absent` state with explicit `allow_drop: true` only after
confirming the target and a recoverable backup. Never declare both states for
the same database. No forced disconnection or automatic retry is attempted.
Serialize administration: inventory and DDL are not one transaction. On failure
check the catalog and any confirmed changes before retrying; creation is not
rolled back automatically. Validate on a disposable instance first.

## Copy to a new database on this instance

`win_mssql_database.copy` is a one-shot execution function, not a state.
Use trusted sources only: the copy includes data, database users, permissions
and executable objects. External references may still point to live systems.

```bash
salt-call --local win_mssql_database.copy ERP ERP_TEST test=True
salt-call --local win_mssql_database.copy ERP ERP_TEST confirm=True
```

Run the second command only after reviewing the preview. Alternatively, in
an explicitly invoked SLS (not a recurring highstate):

```yaml
copy_erp_once:
  module.run:
    - win_mssql_database.copy:
      - source: ERP
      - destination: ERP_TEST
      - instance_name: MSSQLSERVER
      - confirm: true
```

Use a standalone local SQL Server with sysadmin and a visible default backup
path. Only online writable multi-user, unencrypted user databases with ordinary
ROWS and LOG files are supported. Reserve exclusive administration and trusted
local directories accessible to both Salt and SQL Server. Optional `data_directory`
and `log_directory` override the instance defaults. All files get new paths;
logical file names are preserved. The free-space check is an estimate, not a
reservation. `timeout` is per SQL statement (default 3600 seconds).

Preview performs catalog and path checks, not a backup or restore. Applying uses
one temporary checksummed COPY_ONLY full backup, verifies it, restores with MOVE
and verifies ONLINE, writable status and file mapping. Cleanup removes only the
verified temporary file. No overwrite (`overwrite=True` is rejected), disconnects,
source detach or automatic retry. An existing target fails even on repeat.
On failure inspect `phase`, `changes`, `temporary_file` if present, SQL history,
files and database state. A partial restore may remain. Protect retained media
like the source; do not retry blindly or remove another operator's files.
