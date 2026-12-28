# SQL Server Agent notifications

Manage an operator, a SQL Server event alert and the email subscription between them.
Run Salt on the Windows host of the target instance. The extension uses local ODBC
and the SQL Agent stored procedures in `msdb`. It does not install DSC or SMO.

## Example SLS

Save as `agent_notifications.sls` in the Salt file root. Replace the example address.
For a named instance, set the same `instance_name` in all three states.

```yaml
dba_recipient:
  win_mssql_agent_operator.present:
    - name: DBA
    - email_address: dba@example.org
    - enabled: true

io_retry:
  win_mssql_agent_alert.present:
    - name: IO825
    - message_id: 825
    - enabled: true

io_retry_email:
  win_mssql_agent_notification.email_present:
    - name: IO825
    - operator_name: DBA
    - require:
      - win_mssql_agent_operator: dba_recipient
      - win_mssql_agent_alert: io_retry
```

Preview, apply, then run again to check for drift.

```powershell
salt-call --local state.apply agent_notifications test=True
salt-call --local state.apply agent_notifications
salt-call --local state.apply agent_notifications
salt-call --local win_mssql_agent.operator_info DBA
salt-call --local win_mssql_agent.alert_info IO825
salt-call --local win_mssql_agent.notification_info IO825 DBA
```

A successful state verifies the configuration in `msdb`. Email delivery also
requires a running SQL Server Agent with a working mail profile, an enabled
operator with a valid address, and an enabled alert. Only SQL events written to
the Windows application log can trigger these alerts. These states do not
configure Database Mail, enable Agent XPs, restart services or send test mail.

## Reading settings

For reads use `operator_info`, `alert_info`, `notification_info` and
`failsafe_info`. The four `manage_*` functions reject `ensure=info`.
Single reads return `result`, `exists` and `item` (null when absent);
lists return `result` and `items`. Check `result` first. Every item has `id`,
`scope.instance_name`, `settings` and observed `state`. These simple resources
use flat keywords: pass `**item["id"]`, `**item["scope"]` and non-null
`**item["settings"]` to the corresponding execution manager. Notification
identity uses `alert_name` and `operator_name`; its `ensure` reflects only email.
For example, use the `id.name` and `settings` of the `IO825` entry from
`alert_list` or `alert_info` with `manage_alert(name, **settings, test=True)`.
The projection contains `enabled` and exactly one positive selector; the
zero in the raw row is not an input. Null `settings` means unsupported,
not an empty patch. `failsafe_info` similarly projects the method string
in `item.settings`; masks 3, 5 and 6 have no supported input spelling.
Do not treat the string `"None"` (mask zero) as omission.

`notification_info` distinguishes `alert_exists`, `operator_exists`,
`email_enabled` and `exists` (any notification bit). For example, mask 2
means a subscription exists without email. `pending` lists missing parents
(`alert`, `operator`) on reads and conditional create previews. Removing
an already absent email subscription needs no parent creation.

## State behavior

- `win_mssql_agent_operator.present` preserves omitted `email_address` and
  `enabled` properties on existing operators. Supply a nonempty address of
  at most 100 UTF-16 code units to set it. Names cannot contain a percent sign.
- `win_mssql_agent_alert.present` accepts exactly one integer selector,
  `severity` (1–25) or `message_id` (1–2147483647). Switching selectors
  clears the previous selector in the same update. Omit `enabled` to leave it
  unchanged. WMI and performance alerts are outside this state’s scope.
- `win_mssql_agent_notification.email_present` and `.email_absent` manage only
  the email bit of the specified alert/operator pair. Existing pager and
  net send bits are preserved. A preview can show a pending link before the
  parent resources exist. Applying requires both resources.
- Set `allow_drop: true` explicitly for `.absent` and `.email_absent`.
  Removing an operator or alert also removes associated notifications.
  Use `.email_absent` to unsubscribe only one address.
- The execution functions `win_mssql_agent.manage_operator`, `manage_alert`
  and `manage_email_notification` support `ensure=present` or `ensure=absent`.
  Use `test=True` to preview or `confirm=True` to write. Execution preview returns `status: planned`,
  `result: true`, `plan` and empty `changes` for drift. Only State maps a nonempty
  plan to a null result. Verified writes report `applied`; `noop` means no change.
  On failure inspect `error.code` and `error.stage`. A registry `partial` reports
  only confirmed fields; inspect `uncertain` outcomes before any retry. A converged state returns true with empty changes.
  Salt reports each resource separately. A failure does not roll back earlier states.

## Requirements and permissions

Use SQL Server 2012 or newer with EngineEdition 2 or 3. Express is unsupported.
The Minion identity needs access to `msdb`, visibility into `sys.configurations`,
and SELECT on the relevant `dbo.sysoperators`, `dbo.sysalerts` and
`dbo.sysnotifications` tables. Use the exact name casing on case-sensitive instances.

Changes and previews of pending changes check that Agent XPs are enabled
and the caller can execute the selected `dbo.sp_add_*`, `dbo.sp_update_*` or
`dbo.sp_delete_*` procedure for the operator, alert or notification. SQL Server
requires sysadmin for some operations, including updating alerts and updating
or removing notifications. Stored procedures enforce their own permission and
configuration checks at execution time. Read-only inspection requires no write grants.

## Fail-safe operator

An instance has one fail-safe assignment. This example uses the operator
created by `dba_recipient` in the SLS above. The operator must exist.

```yaml
agent_fallback:
  win_mssql_agent_failsafe.managed:
    - name: DBA
    - notification_method: NotifyEmail
    - require:
      - win_mssql_agent_operator: dba_recipient
```

The [SqlAgentFailsafe](https://github.com/dsccommunity/SqlServerDsc/blob/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/source/DSCResources/DSC_SqlAgentFailsafe/DSC_SqlAgentFailsafe.psm1)
methods are `"None"` (0), `NotifyEmail` (1), `Pager` (2), `NetSend` (4) and
`NotifyAll` (7). Omitting the method preserves the current mask or defaults to 0
on first assignment. Select a delivery method explicitly and configure the
corresponding operator addresses. Replacement requires `allow_replace: true`.
To clear only the matching assignment, specify the exact operator name,
`ensure: absent` and `allow_drop: true`. The operator itself remains in place.

```powershell
salt-call --local win_mssql_agent.failsafe_info
salt-call --local win_mssql_agent.manage_failsafe DBA notification_method=NotifyEmail test=True
```

Fail-safe management requires sysadmin. It follows Microsoft's
[SMO read](https://github.com/microsoft/sqlmanagementobjects/blob/main/src/Microsoft/SqlServer/Management/SqlEnum/xml/agent_alertsystem.xml)
and [write](https://github.com/microsoft/sqlmanagementobjects/blob/main/src/Microsoft/SqlServer/Management/Smo/AlertSystemBase.cs)
paths using the internal SQL Server procedures `xp_instance_regread` and
`sp_MSsetalertinfo`. These interfaces can change between builds. The module
checks for the setter before writing and reads back **only the name and mask**.
Changing an operator address alone does not rewrite the assignment. Cached
addresses and delivery are not verified; check them on the target build.
A missing operator blocks apply; if the assignment already matches but its
operator is missing, preview fails rather than claiming an empty plan.
Registry writes cannot be rolled back in a SQL transaction. Inspect the
assignment after any verification failure.

## Integration tests

Use an isolated Windows instance with trusted TLS, Windows authentication,
Agent XPs enabled, and no conflicting alert for severity 17 or message 825.
Install the project with its test dependencies first. The opt-in test creates
a unique operator and a disabled alert, switches both selectors, adds and removes
the link, checks idempotence and cleans up the objects.

```powershell
$env:SALTEXT_MSSQL_AGENT_TEST_INSTANCE = 'DSCSQLTEST'
python -m pytest -q tests/integration/states/test_win_mssql_agent.py
```

The instance-wide fail-safe test additionally requires
`$env:SALTEXT_MSSQL_TEST_FAILSAFE = '1'`. It skips instances that already
have a fail-safe operator. Use an isolated test instance only.

## References

- SqlServerDsc [SqlAgentOperator](https://github.com/dsccommunity/SqlServerDsc/blob/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/source/DSCResources/DSC_SqlAgentOperator/DSC_SqlAgentOperator.psm1) and [SqlAgentAlert](https://github.com/dsccommunity/SqlServerDsc/blob/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/source/Classes/020.SqlAgentAlert.ps1)
- Microsoft Learn [sp_add_operator](https://learn.microsoft.com/en-us/sql/relational-databases/system-stored-procedures/sp-add-operator-transact-sql), [sp_update_alert](https://learn.microsoft.com/en-us/sql/relational-databases/system-stored-procedures/sp-update-alert-transact-sql) and [sp_add_notification](https://learn.microsoft.com/en-us/sql/relational-databases/system-stored-procedures/sp-add-notification-transact-sql)

## Inventory

`win_mssql_agent.operator_list` and `win_mssql_agent.alert_list` read operators and alerts respectively in name and ID order. They require SELECT on the corresponding msdb tables, not a running Agent. An empty list is different from a failed read. No message bodies or commands are returned.
