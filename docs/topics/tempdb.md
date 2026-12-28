# Managing existing tempdb files

Read `win_mssql_tempdb.info` first (`item.state.files` and `item.state.totals`). Use the exact logical names, not paths.
Management requires a local standalone SQL Server 2019 instance (engine edition
2 or 3, clustering and HADR disabled), sysadmin, and exclusive administration.
Check disk capacity and allow time for file initialization. Preview does not
reserve space. Keep all data files equally sized with equal growth increments;
only explicitly listed files and properties are managed.

```yaml
tempdb_file_settings:
  win_mssql_tempdb.managed:
    - instance_name: MSSQLSERVER
    - settings:
        files:
          tempdev:
            size_mb: 1024
            growth_mb: 64
          templog:
            growth_mb: 64
```

Use Salt test mode before applying. For direct execution, preview with
`win_mssql_tempdb.manage settings='{"files":{"tempdev":{"growth_mb":64}}}' test=True`.
Replace `test=True` with `confirm=True` only after review. Flags must be
booleans. Execution preview returns `result: true` with `status: planned` and
`plan.files` for drift. State preview returns `result: null` for a plan; a match returns true with
empty changes. A normal state apply supplies confirmation.

- Specify one or both properties as integers from 1 to 2097151 MB, subject to
  file, engine and storage limits. `growth_mb` sets fixed growth, replacing
  percentage growth if present. It cannot disable growth.
- `size_mb` targets the configured startup size in
  [sys.master_files](https://learn.microsoft.com/en-us/sql/relational-databases/system-catalog-views/sys-master-files-transact-sql?view=sql-server-ver15).
  An exact match remains a no-op even if `tempdb.sys.database_files` reports a
  larger current size after autogrowth. Otherwise the new size must exceed
  **both** sizes under the [MODIFY FILE rules](https://learn.microsoft.com/en-us/sql/t-sql/statements/alter-database-transact-sql-file-and-filegroup-options?view=sql-server-ver15).
  No shrink, add, remove, move, restart, file-count policy or automatic sizing.

The full mapping is checked before writes. Each property is a separate
autocommit operation with a catalog guard and readback. This is not atomic.
Concurrent growth or administration can invalidate verification. On failure,
`changes.files` contains only the verified prefix.
An error remains a failure even after matching readback. Inspect all files
before retrying; an unverified write may have committed. There is no automatic
retry or rollback. Offline tests do not establish native SQL qualification.

`item.settings.files` maps exact logical names to positive whole MiB values
accepted by `manage`. The size comes from configured pages, not current usage.
`item.metadata.omitted` explains excluded values such as percentages, zero and fractional MiB.
Never round them or submit empty settings. Preview with the same instance and
`settings=item["settings"]`; inventory alone does not establish write eligibility. On failure,
`observed` records matching readback after an exception separately from
confirmed `changes` in both execution and state.
Check `phase` and `uncertain` and inspect the files before retrying.
