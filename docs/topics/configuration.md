# SQL Server configuration management

The `win_mssql_configuration` execution module reads `sys.configurations`
and changes options through `sp_configure` and `RECONFIGURE`.

Examples:

```yaml
maxdop:
  win_mssql_maxdop.managed:
    - value: 8

memory:
  win_mssql_memory.managed:
    - min_memory_mb: 2048
    - max_memory_mb: 32768
```

Generic options can be managed with:

```yaml
remote_access:
  win_mssql_configuration.managed:
    - name: remote access
    - value: 1
```

The execution module checks the option's supported minimum and maximum values.
Advanced options are temporarily enabled when necessary and restored to their
previous setting. Options that are not dynamic may require a SQL Server service
restart; the state reports this rather than claiming immediate activation.

Memory changes should be planned together. When changing both minimum and
maximum memory, apply the safe order to avoid temporarily configuring a minimum
above the maximum or a maximum below the minimum.
