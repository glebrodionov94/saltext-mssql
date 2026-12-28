# SQL Server Agent mail

Use `win_mssql_agent_mail` to associate the local SQL Server Agent with an
existing [Database Mail profile](database-mail.md). This does not create an
account, change profile grants, enable server features, send mail or manage
operators. Use a sysadmin connection to a Windows SQL Server instance with
Agent and Database Mail support (SQL Server 2012 or later, engine edition 2
or 3). Enable Database Mail XPs and msdb Service Broker before selecting a
profile. Verify that Agent can use the profile separately.

```powershell
salt-call --local win_mssql_agent_mail.info instance_name=MSSQLSERVER
salt-call --local win_mssql_agent_mail.manage enabled=True profile_name=Ops test=True
salt-call --local win_mssql_agent_mail.disable instance_name=MSSQLSERVER test=True
```

Replace `test=True` with `confirm=True` to apply one operation. In a state,
`name` is only a label. Omit `profile_name` when setting `enabled: false`.
Disabling clears the instance-wide Database Mail association, even if a
different profile was previously selected. It never deletes a profile.

```yaml
agent-notifications:
  win_mssql_agent_mail.managed:
    - instance_name: MSSQLSERVER
    - profile_name: Ops
```

`info.item.state` reports the configured `enabled` flag, `profile_name`, whether it
resolves in msdb (`profile_exists`) and `save_in_sent_folder`. The first two
come from the instance registry via `xp_instance_regread`, as in SMO, not
from the legacy `email_profile` column. Profiles are compared by msdb ID
using the database collation. As in [SqlAgentMail](https://github.com/dsccommunity/SqlServerDsc/blob/201864850a889d89722cbbc75d5cadfd0b3fb6ba/source/Classes/020.SqlAgentMail.ps1),
only one association is possible. Unlike the profile-keyed DSC resource,
this state owns the instance association. Optional `save_in_sent_folder`
is an additional Agent property (`email_save_in_sent_folder` from
`sp_get_sqlagent_properties`), not a guarantee of Database Mail retention.
Omission preserves it. Missing or invalid flag metadata blocks reconciliation.

An execution preview returns `status: planned`, `result: true`, a `plan` and
empty `changes` for drift. Only Salt State maps this to `result: null`. Apply sends only changed properties
to `sp_set_sqlagent_properties` and checks configured values again. Use an
exclusive change window: registry changes are not transactional. Inspect
`info` after any error; a failed write or verification may leave partial changes.

**Schedule a separate SQL Server Agent restart after a change.** No service
is restarted. `restart_required` indicates the impact of this operation, not
whether an earlier change is still pending. Matching settings return success
without writes and do not prove that the running Agent has reloaded them.

Use `info.item.settings` with `manage(**settings, test=True)` on the same instance.
The singleton has an empty `id` and `scope.instance_name`. Its three settings
remain flat keyword arguments in execution and State. A stale or incomplete binding has null settings. `phase` identifies the stage
and `status` distinguishes `planned`, `applied`, `noop`, `failed`, `partial`
and `uncertain`. On a failed verification, `changes` contains only requested
values confirmed by readback with matching profile IDs. `activation` is
`restart_after_apply` for a plan, `restart_required` for verified changes,
`inspect` after a possibly partial write and `unknown` otherwise. Do not
restart on a failure just because `restart_required` is true.
