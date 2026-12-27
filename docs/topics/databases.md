# Local database lifecycle

Use `win_mssql_database.list`, `info` and `exists` for discovery. The original
`win_mssql.database_list` and `win_mssql.database_info` remain available.
The list is limited to visible databases. Use the exact catalog spelling.
Only `result: true` with `exists: false` means verified absence. To prove
absence even for offline databases, the login needs ALTER ANY DATABASE or
CREATE DATABASE in master. Restrict access to detailed paths and owner names.

```yaml
ERP:
  win_mssql_database.present:
    - instance_name: MSSQLSERVER
    - recovery_model: FULL
    - compatibility_level: 150
```

Preview with `state.apply databases test=True` before applying `databases.sls`.
Repeat to check empty changes. `present` and `managed` create if missing;
`create` never alters an existing database; `alter` never creates one.
Omitted properties are preserved. Collation is creation-only. Preview is a
plan, not proof that SQL accepts a collation, owner or privileges. Set only
levels supported by the target. A recovery model change can break a log backup
chain; review backup requirements separately. Use [database options](database-options.md)
for statistics, page verification and scoped settings.

```bash
salt-call --local win_mssql_database.list detailed=True
salt-call --local win_mssql_database.info ERP include_files=False
salt-call --local win_mssql_database.exists ERP
salt-call --local win_mssql_database.create ERP recovery_model=FULL test=True
salt-call --local win_mssql_database.alter ERP compatibility_level=150 test=True
salt-call --local win_mssql_database.drop ERP allow_drop=True test=True
```

Replace `test=True` with `confirm=True` to apply an execution request.
Execution previews return `test: true` and `result: true` on success; `changes` is only a plan. State previews return `result: null` for a planned change. For retirement use a separate
`win_mssql_database.absent` state with explicit `allow_drop: true` only after
confirming the target and a recoverable backup. Never declare both states for
the same database. No forced disconnection or automatic retry is attempted.
Serialize administration: inventory and DDL are not one transaction. On failure
check the catalog and any confirmed changes before retrying; creation is not
rolled back automatically. Validate on a disposable instance first.
