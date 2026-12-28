# SQL Server configuration management

The `win_mssql_configuration` execution module reads `sys.configurations`
and changes options through `sp_configure` and `RECONFIGURE`.

Examples:

```yaml
maxdop:
  win_mssql_maxdop.managed:
    - settings: {value: 8}

memory:
  win_mssql_memory.managed:
    - settings: {min_memory_mb: 2048, max_memory_mb: 32768}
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
failure with empty changes. The execution planner issues no writes.

`options` returns `items`. Each row has `id.name`, `scope.instance_name`,
`settings` and `state` (catalog values and bounds). `option_info` returns
`exists`, the same `item` (null when absent) and `pending_options`, a mapping of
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
writing, even if another option is pending. The execution functions `set_option`
and `settings` use `test=True` to preview and require literal `confirm=True`
to apply. These functions own all planning, writing and verification.

```bash
salt 'sql-lab' win_mssql_configuration.set_option name='remote access' value=1 test=True
salt 'sql-lab' win_mssql_configuration.settings options='{"remote access": 1}' test=True
```

A successful execution preview returns `result: true`, `status: planned`, a
nonempty `plan` and empty `changes`. The state maps that plan to `changes`
and `result: null`. `noop` has no changes; `applied` reports verified values.
On `failed`, `partial` or `uncertain`, check `error.code` and `error.stage`.
Only confirmed progress belongs in `changes`; never blindly retry a write.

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

## Manage several options together

`win_mssql_configuration.settings` groups several single-option requests in
one state. This is a Salt convenience beyond the `SqlConfiguration` example
above. The state ID (`name`) is a label, not an option or instance selector.
Use only one owner for each setting: do not also manage these options with
`managed`, a memory state or a MAXDOP state.

```yaml
workload_limits:
  win_mssql_configuration.settings:
    - instance_name: MSSQLSERVER
    - options:
        min server memory (MB): 2048
        max server memory (MB): 32768
        max degree of parallelism: 4
```

Supply a nonempty dictionary with unique, case-insensitive catalog names and
integer values or decimal integer strings. Omitted options are not reset.
One `options` snapshot supplies the bounds, advanced flag and pending checks
for the whole plan. Invalid input, unsafe memory bounds or a conflicting
pending change block the batch before writes, even if the conflicting option
also appears in the dictionary. A raised minimum that exceeds the old maximum
requires raising the maximum first. When lowering both, the minimum goes first.

Use a boolean test flag. Preview returns `result: null` for a planned update
and `changes` keyed by catalog name with `old` and `new` values. A matching
request returns `result: true` and empty changes without writing. A static
option needing a restart goes last; split multiple such updates across
separately approved restart windows. Check the restart notice even on repeat.
The state does not restart services.

Keep exclusive access throughout. Apply calls `set_option` separately for
each change, retaining its fresh checks and temporary flag handling, then
reads the catalog again to verify all requested options. This is **not a
transaction**. On a failed write the state stops, retains provider-reported
changes and does not retry or roll back. Failed final verification also returns
`result: false`. Inspect the catalog and advanced flag before proceeding.

## Replay and activation (0.1.0)

`option_info` reads the catalog once. Like `diff` and `settings`, it matches
names by casefold, rejects ambiguous rows and accepts SQL bits as booleans
or exact integers 0/1. Writes use the catalog spelling. Pass the returned
`item.settings` mapping as `options` to `diff` or `settings`. It is empty
for invalid configured bounds, unresolved dynamic differences
and a configured zero maximum memory. Do not substitute `value_in_use`.

For both configuration states, `activation.pending_restart` lists the managed
static options that need a restart. `activation.phase` is `planned` for a
preview with changes and `observed` for a verified apply or unchanged repeat.
`settings` also returns `changed_fields` by catalog name for each delta:
`value` means a configured change; `value_in_use` means activation alone.
Neither field triggers `onchanges`. Check execution `pending` to assess the
whole instance. The two state metadata fields are not a restart command.

In 0.1.0, `win_mssql_service.running` and `.stopped` use `name` only as a
label. **Always specify `instance_name`**, including `MSSQLSERVER` for the
default engine. Use an integer `timeout` in seconds (minimum 5). A stop needs
`allow_stop: true` even in test mode. An unstable or unknown status blocks the
state. Both call `win_mssql_instance.manage_service` with `runtime_state`
set to `running` or `stopped`; SCM readback does not prove SQL readiness.
A concurrent transition with no command issued produces no changes.
SCM status does not establish SQL readiness.

```yaml
reports_engine:
  win_mssql_service.running:
    - instance_name: REPORTS
    - timeout: 60
```
