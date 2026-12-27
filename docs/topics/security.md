# Security and authentication

## Local connection identity

The extension connects only to SQL Server instances installed on the same host
as the Salt Minion. By default, ODBC uses Windows Integrated Authentication
under the Minion service identity.

Grant the Minion identity only the permissions needed for its enabled features.
Read-only inventory should not require sysadmin. Administrative states such as
login management, server configuration, backup, restore, Always On, and
replication require broader permissions; see Microsoft's SQL Server permission
documentation for the relevant operations.

## SQL Authentication

Use Windows authentication unless the instance requires a separate SQL identity.
`win_mssql:instances:<name>` selects a local instance, not a host or DSN.
`MSSQLSERVER` selects `localhost`; a named instance selects `localhost\NAME`.
Use 1–16 characters from `[A-Za-z0-9_$#]`. Do not supply a protocol, host,
port, backslash or connection string. Names match without regard to case;
duplicate matches are rejected. The helper does not discover or install instances.

An absent profile uses Windows authentication. Do not put SQL credentials in a
Windows profile. Set `authentication: sql` explicitly and supply both `username`
and `password` as **resolved strings in protected Pillar**. A malformed profile,
unknown connection setting, empty or non-string credential, NUL or unresolved
`sdb:` reference fails before a connection is opened. No retry with the Minion
identity is attempted after a SQL login failure. Keep the driver's default
preference (Microsoft ODBC Driver 18, then 17), or pin `driver` to the exact
installed name, e.g. `ODBC Driver 17 for SQL Server`.

### Resolve once when compiling Pillar

A plain YAML `sdb://...` value is not a request for this extension to fetch a
secret. Use external Pillar that already supplies the value, **or** perform a
single Salt lookup in a protected Pillar template. Example for `jinja|yaml` on
a Pillar compiler with `sdb.get` and an authorized SDB profile named `fixture`:

```yaml
win_mssql:
  instances:
    MSSQLSERVER:
      authentication: sql
      username: fixture
      password: {{ salt['sdb.get']('sdb://fixture/sql/password', strict=True) | tojson }}
```

Replace the synthetic profile, key and login before deployment. `tojson` quotes
strings and preserves null as null. Do not use a default password, stringify a
missing value or render secrets into state SLS, CLI arguments, Grains or Git.
Scope this Pillar to the intended Minion. Stop on compilation errors; do not
submit jobs with missing or stale Pillar. Refresh Pillar after rotating the
secret. The connection helper never calls SDB or follows a returned URI.
This contract covers connection profiles, not login creation or service accounts.

### Diagnostics and verification

The shared ODBC adapter reports the failed operation rather than driver text,
SQL, credentials or connection strings. For example, `win_mssql.ping` returns
`result: false`, `error_type: ODBCError` and `error: ODBC connection failed` on
a driver connection failure. Check the selected instance, installed driver,
certificate and account permissions locally. After a statement or commit error,
verify the actual outcome before retrying. Do not enable ODBC tracing or share
Pillar, renderer or secret-provider diagnostics to troubleshoot a job.

Keep compiler logs private. Salt 3008.2 can log **rendered Pillar values** at
DEBUG and include the template, SDB URI and provider exception in a render
error even at CRITICAL. Do not enable debug or trace logging on the compiler.
Require providers to omit secrets from exceptions. The extension cannot
redact diagnostics emitted before it receives Pillar. When Pillar contains
`_errors`, `win_mssql.ping` reports `Pillar compilation failed` without
attempting Windows authentication or opening ODBC.

`tests/unit/test_sdb_integration.py` compiles a private `top.sls` and the
profile above with `file_client: local`, `fixture: {driver: env}` and the URI
`sdb://fixture/SALTEXT_MSSQL_FIXTURE_PASSWORD`. The environment variable is
synthetic and process-local. One strict lookup supplies repeated probes;
missing, empty and unresolved results and an SDB error stop before ODBC.
The recording driver echoes the connection string in an exception. The test
checks execution results and logs, a Salt connectivity beacon event packed
and unpacked in memory, and the loaded returner JSONL file. This does not
exercise a live SQL connection, Vault or delivery to a master.

`tests/unit/test_connection_security.py` exercises Salt Jinja, YAML and
`sdb.get` with a synthetic backend and recording ODBC driver. It checks one
lookup per render across repeated probes, rejection of unusable results,
execution returns, database previews, logs, connectivity events and the JSONL
summary. Separate fixtures inject PowerShell failures in host TLS and report
server inventory. These checks do not qualify a live Vault deployment, a Salt
event bus, or third-party logging and returners.

### Local PowerShell diagnostics

`win_mssql_host` and `win_mssql_reporting` translate known PowerShell error
codes into local guidance. Unexpected provider exceptions, malformed snapshots
and nonnumeric installer exit codes fail without forwarding subprocess output
or exception text to state comments. A failed verification can still report
`write_completed` or `completed`; inspect the host before retrying. Valid
inventory includes service identities, configuration and URL reservations.
Treat it as private and never store credentials in these fields.

`tests/unit/test_provider_privacy.py` substitutes `subprocess.run` and local
instance discovery. Synthetic connection strings in timeouts, stderr, malformed
JSON and unexpected response fields are checked against execution results,
state returns and captured Python logs. No native WMI change, installer or
service operation is performed. This does not cover Windows diagnostic logs.

## Native backup media

Use a local absolute Windows path, a reviewed UNC path or a supported native
S3 URL. Configure S3 credentials separately. Never put tokens, passwords or
signed query strings in paths, URLs or Salt arguments. Successful calls can
include the validated media location; failures omit it and suppress provider
exception text. Use literal booleans for `checksum` (default `true`).
`verify_backup` runs `RESTORE VERIFYONLY` and is not a recovery test.

## Destructive operations

Dropping databases, logins, users, roles, and credentials requires explicit
opt-in parameters such as `allow_drop=True`. Restore replacement requires
`replace=True`. Salt test mode must never execute these operations.

## TLS

ODBC always sends `Encrypt=yes`. Omit `encrypt` or use the boolean `true`.
Certificate validation is on by default. Install a certificate trusted by
Windows that matches the local connection name. Only in a controlled lab, set
`trust_server_certificate: true` under the selected instance to skip verification
without disabling encryption. `false` restores validation. Quoted booleans,
numbers and null are rejected; there is no automatic trust fallback.

## Read-only permission preflight

Run `salt 'sql-lab' win_mssql.prerequisites database_name=ERP` under the
actual Minion. Compare with `salt-call --local win_mssql.prerequisites`:
the interactive process may differ from the configured `salt-minion` service.
SCM shows configured identities, not proof that a service has restarted.
The SQL session reports original and effective login and authentication
scheme separately. A domain account ending in `$` may be a gMSA, standalone
managed account or computer; confirm in AD. Inaccessible facts are unknown.

`result` describes the query, not readiness. Each status covers only the
named operation. Inspect `missing` and `unknown` separately. The query runs
in master unless a database is supplied. No database enumeration or writes.

| Operation | SQL check | Separate checks |
|---|---|---|
| All database names | VIEW ANY DATABASE | Restricted visibility can still inventory accessible databases |
| sp_configure | ALTER SETTINGS | Service restart rights are separate |
| Agent fail-safe | sysadmin | For job reads prefer scoped msdb roles and object permissions |
| Full backup | BACKUP DATABASE in the selected database | Engine writes target; log backup needs BACKUP LOG |
| Restore to new database | CREATE ANY DATABASE (server path) | Engine reads source and writes files; existing DB restore and alternate role paths differ |
| AG administration | ALTER ANY AVAILABILITY GROUP | Check cluster rights, endpoints and replica connectivity separately |
| Distributor setup | sysadmin | Snapshot ACLs for agent identities |
| Server audit | ALTER ANY SERVER AUDIT | Check audit target ACLs separately |
| Report catalog provisioning | sysadmin | Local admin, provider and report service ACLs |

Service file access stays unknown: the caller cannot prove it from its own
Windows token. This is not a comprehensive authorization decision. No rights
are granted. For example, an administrator can review these alternatives
for **existing** principals; select only the one required for the task:

```tsql
-- Inventory of database names only, not server administration:
GRANT VIEW ANY DATABASE TO [CORP\InventoryReader];
-- Separate mapped user, only within the selected database:
USE [ERP];
GRANT BACKUP DATABASE TO [BackupOperator];
```

Keep identity reports private. Failed probes omit driver messages. Supply
resolved protected Pillar credentials; this check does not validate SDB resolution.
