# Client aliases, default directories, trace flags and Database Mail

The Windows Minion performs all operations locally. The examples below are
independent SLS fragments. Use `test=True` first. The execution functions
require `confirm=True` for changes. No state in this guide restarts services.

## SQL client aliases

```yaml
erp_client:
  win_mssql_alias.present:
    - name: ERP
    - settings:
        server_name: sql01.example.org
        tcp_port: 1433

erp_named_instance:
  win_mssql_alias.present:
    - name: ERP-Reports
    - settings:
        server_name: 'sql01.example.org\REPORTS'
        use_dynamic_tcp_port: true

erp_pipe:
  win_mssql_alias.present:
    - name: ERP-Pipe
    - settings:
        server_name: SQL01
        protocol: NP
```

Aliases are local SQL client settings in the HKLM ConnectTo registry key.
The target host is configuration data. The Minion never connects to that
host or tests its reachability. Verify that the intended client driver uses
these aliases. The module reserves localhost and loopback names used for
local administration.

TCP defaults to port 1433. Omit the port for dynamic TCP. Named Pipes
accepts a host or a host with an instance suffix and builds the standard
pipe name. Custom pipe paths are outside scope. Grant registry write access
in the relevant 32-bit and 64-bit views. The module preflights both views
on 64-bit Windows, repairs drift in either and attempts to restore prior
values if a later write fails. To remove an alias use
`win_mssql_alias.absent` with `allow_drop: true`.

## Default directories

```yaml
default_data:
  win_mssql_database_default_location.managed:
    - name: Data
    - instance_name: MSSQLSERVER
    - path: 'D:\SQL\Data'

default_log:
  win_mssql_database_default_location.managed:
    - name: Log
    - path: 'L:\SQL\Log'

default_backup:
  win_mssql_database_default_location.managed:
    - name: Backup
    - path: 'B:\SQL\Backup'
```

Directory and trace flag operations require a discovered, running local
standalone instance of SQL Server 2012 or later and ODBC access to master.
Failover cluster instances are rejected. Directory changes require write
access to the instance's MSSQLServer registry key. The state manages
DefaultData, DefaultLog or BackupDirectory. A null value in
`location_info` means there is no explicit directory override.

Create directories and grant the SQL service identity access beforehand.
Existence is checked using the Minion identity. Use absolute local paths.
These settings leave existing files in place. Plan a controlled restart for
data and log directory changes.

## Persistent trace flags

```yaml
sql_startup_flags:
  win_mssql_trace_flag.managed:
    - instance_name: MSSQLSERVER
    - settings: {include: [3226]}
```

`name` is a label, not the instance selector. The local Windows PowerShell process
accesses the SQL Server WMI provider's STARTUPPARAMETERS property. The Minion
needs permission to read and update it. Choose one mode per instance.

| Argument | Effect |
| --- | --- |
| `include` and/or `exclude` | Add or remove specified positive flag numbers while retaining other flags. |
| `flags` | Reconcile the entire set of uppercase `-T` startup flags to a nonempty list. |
| `clear_all: true` | Remove all uppercase `-T` startup flags. |

Removal requires `allow_remove: true`, including removals caused by an
exact list. Lowercase `-t` and unrelated startup parameters are retained.
The state refuses ambiguous startup strings. Verify individual flag support
for your SQL Server build. No DBCC commands are executed. The state compares
persistent configuration only. A change returns `restart_required: true`.
An unchanged run does not establish whether a restart has taken place.

## Database Mail

```yaml
enable_database_mail:
  win_mssql_configuration.managed:
    - name: Database Mail XPs
    - value: 1

operations_mail:
  win_mssql_database_mail.managed:
    - name: Operations
    - profile_name: OpsProfile
    - settings:
        email_address: ops@example.org
        display_name: SQL Operations
        reply_to_address: dba@example.org
        mail_server_name: smtp.example.org
        tcp_port: 587
        enable_ssl: true
        use_default_credentials: true
    - require:
      - win_mssql_configuration: enable_database_mail
```

Use an edition with Database Mail support, the local sysadmin role and
an enabled msdb Service Broker. The mail state checks current prerequisites.
A preview of the preceding configuration state does not activate XPs.
Apply that prerequisite separately before previewing a new mail configuration.

The state creates or updates the account and profile, appends the association
after existing accounts and verifies the result before committing in msdb.
New accounts default to TLS, port 25 and anonymous SMTP. Use
`use_default_credentials: true` for the Database Engine service identity.
Select a trusted SMTP host that supports the chosen authentication and TLS
settings. Accounts with stored SMTP usernames are excluded. Unspecified
optional fields are preserved on existing accounts. The optional
`description` applies to both objects. Setting `logging_level` to Normal,
Extended or Verbose changes logging for the entire instance.

Unlike the upstream example, new profiles stay private. The state leaves
principal grants, default profiles and SQL Agent mail selection unchanged.
It sends no test email. Check consumers such as SQL Agent before removal.
`win_mssql_database_mail.absent` requires the account name, `profile_name`
and `allow_drop: true`. It only removes an associated pair without other
memberships or principal grants.

## Inspect configured values

```powershell
salt-call --local win_mssql_instance.alias_info ERP
salt-call --local win_mssql_instance.location_info Data
salt-call --local win_mssql_instance.trace_flags
salt-call --local win_mssql_database_mail.info Operations OpsProfile
```

## Windows integration checks

Use a dedicated standalone test host. Set `SALTEXT_MSSQL_INSTANCE_TEST` to the
instance name and run `python -m unittest tests.integration.states.test_win_mssql_instance`.
This previews startup and directory changes. Set
`SALTEXT_MSSQL_INSTANCE_TEST_ALIAS=1` or `SALTEXT_MSSQL_INSTANCE_TEST_MAIL=1`
to opt into creation, update and cleanup of a temporary alias or a private
mail account/profile pair. Mail tests require the prerequisites above.

## References

- [SqlServerDsc resources at the reviewed revision](https://github.com/dsccommunity/SqlServerDsc/tree/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/source/DSCResources)
- [SQL Server service startup options](https://learn.microsoft.com/en-us/sql/database-engine/configure-windows/database-engine-service-startup-options)
- [Database Mail accounts](https://learn.microsoft.com/en-us/sql/relational-databases/system-stored-procedures/sysmail-add-account-sp-transact-sql)
- [Database Mail profile associations](https://learn.microsoft.com/en-us/sql/relational-databases/system-stored-procedures/sysmail-add-profileaccount-sp-transact-sql)

## Startup parameters

`win_mssql_instance.startup_parameters` reads configured master data, log and error log paths and both trace flag families. The state of the same name and `win_mssql_instance.manage_startup_parameters` manage explicit exact `trace_flags` and `internal_trace_flags` lists only. Omitted families and other switches are preserved. Removing flags requires `allow_remove=True`. Do not combine with another trace flag state. Use only vendor-approved flags. No relocation or automatic restart. Readback verifies configured values, not active flags.

## Reusing instance settings (0.1.0)

Instance reads return `result`, `exists` and `item` (`null` for an absent
alias). Keep `item.id` and `item.scope` as selectors. Pass nonempty
`item.settings` as `settings` to the matching execution function or state.
The simple directory operation takes `path` directly. Never replay `item.state`.
For startup and alias settings omit unmanaged keys, not explicit nulls.

```bash
salt-call --local win_mssql_instance.manage_alias name=ERP settings='{"server_name":"SQL01"}' test=True
salt-call --local win_mssql_instance.manage_trace_flags instance_name=ERP settings='{"include":[3226]}' test=True
salt-call --local win_mssql_instance.manage_startup_parameters instance_name=ERP settings='{"trace_flags":[3226]}' test=True
```

Preview returns a `plan` only for `status: planned`. Use `confirm=True` instead
of `test=True` to apply after review. `noop` never writes. Check the registry
or WMI manually on an uncertain write; no automatic retry or restart.

- `alias_info` supplies `settings` for a recognized TCP or named pipe target
  shared by all applicable views. `conflict: true` includes one missing view.
  Conflicts, absence and unrecognized formats yield no settings. Do not pick
  one view automatically: applying a target reconciles both views.
- `location_info` supplies `settings.path` for a valid existing local override.
  `inherited: true` and `path: null` are observations, not permission to delete
  an override. Reset to inheritance is not supported.
- `trace_flags` projects an empty set as `clear_all: true`, not `flags: []`.
  Supply unique integer flags from 1 to 2147483647. Duplicate inputs or
  duplicate, zero or out-of-range stored flags now fail instead of collapsing.
  `startup_parameters` → `item.settings` contains only the two exact flag lists, not
  startup paths. Neither projection grants `allow_remove`. Choose one owner.
- `win_mssql_service_account.managed` exposes `restart_pending` as the observed
  running/configured SID mismatch (true, false or null if unknown), separate
  from `restart_required`. A forced password refresh can require a restart
  with matching SIDs. A stopped service needs a later start, not a restart.
  Do not leave `force: true` in recurring highstate.