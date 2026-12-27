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

## Mapping DSC `SqlConfiguration` to Salt

Use `win_mssql_configuration.managed` for one option per state. For example:

```yaml
remote_access:
  win_mssql_configuration.managed:
    - name: remote access
    - value: 1
```

| DSC property | Salt equivalent |
| --- | --- |
| `ServerName` | Target the minion running SQL Server. Connections are local only. |
| `InstanceName` | `instance_name` defaults to `MSSQLSERVER` if omitted. |
| `OptionName` | `name` (defaults to the state ID in SLS). |
| `OptionValue` | `value` is required. Omission does not reset the option. |
| `RestartService`, `RestartTimeout` | Neither is a Salt module argument. Schedule any restart and timeout in the formula using standard Salt service states. |

## Before changing an option

Reserve exclusive configuration access for the entire operation. `RECONFIGURE`
acts on the **whole instance**. No catalog check can prevent another session from
staging a change between the last check and the command. Do not run these states
in parallel with another administrator, job or configuration tool.

Read the current values before applying:

```bash
salt 'sql-lab' win_mssql_configuration.options
salt 'sql-lab' win_mssql_configuration.option_info name='remote access'
```

If either read fails, Salt returns `result: false` and a generic error instead
of the provider's exception text. Check instance connectivity and access to
`sys.configurations`. A failed read is not an empty catalog or an unknown
option. If the initial option or advanced flag read fails, `managed` reports
failure with empty changes and does not call `set_option`, even in test mode.

`option_info` returns the requested `option` and `pending_options`, a mapping of
other names to configured and active value pairs. A difference does not prove a
change is awaiting activation. The guard conservatively blocks writes even for
unrelated static differences. It recognizes the dynamic memory defaults of 0
configured and 16 MB minimum or 2147483647 MB maximum effective. Investigate
other differences with the responsible administrator, rather than issuing a
blanket `RECONFIGURE` to clear the check.

The generic state accepts integers or decimal integer strings within the catalog
bounds, not booleans or floats. With `test=True`, `managed` reports a planned
change as `result: null` without writing. Applying the state authorizes the
write. An unchanged repeat returns `result: true` and empty `changes` without
writing, even if another option is pending. The execution function `set_option`
requires literal `confirm=True` and has **no preview**.

## Activation and recovery

The module checks the catalog before each `sp_configure` and again before
`RECONFIGURE`, including temporary changes to `show advanced options`. An
already enabled flag stays enabled. Managing that flag directly reconciles both
configured and active values. A static option whose configured and active values
differ yields `pending_restart: true` on successful `set_option`. The state
names the instance alongside `restart required` in its comment even on an unchanged repeat. Neither
restarts SQL Server. A formula watching only state changes will miss that repeat.
Unexpected dynamic discrepancies fail verification, not a restart check.

After a failure, read both the target and the flag again before retrying. Writes
are not transactional. A temporary flag is restored on a fresh connection only
when safe. Cleanup permits the exact static target difference verified after a
successful `RECONFIGURE`; it will not activate another pending option or retry a
failed target activation. The flag may therefore remain enabled. `cleanup_error`
reports the separate cleanup failure; `manual_intervention_required` concerns
unverified flag restoration only. A false value does **not** prove the target
was rolled back. If only cleanup fails, the state retains independently
verified target changes while still returning failure.

## Memory ordering

Memory changes should be planned together. When changing both minimum and
maximum memory, apply the safe order to avoid temporarily configuring a minimum
above the maximum or a maximum below the minimum.
