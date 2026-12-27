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

SQL Authentication is an explicit alternative. Store passwords in protected
Pillar or SDB data, never in SLS files, Grains, return data, or Git.

Example Pillar:

```yaml
win_mssql:
  instances:
    MSSQLSERVER:
      authentication: sql
      username: salt_mssql
      password: sdb://vault/secret/sql/salt_mssql
  security:
    sql_logins:
      reporting_app:
        password: sdb://vault/secret/sql/reporting_app
```

The execution module never returns password values. SQL login creation reads
the password from the named Pillar profile. State changes and logs must not
include secret material.

## Destructive operations

Dropping databases, logins, users, roles, and credentials requires explicit
opt-in parameters such as `allow_drop=True`. Restore replacement requires
`replace=True`. Salt test mode must never execute these operations.

## TLS

ODBC encryption is enabled by default. Certificate validation is not disabled
automatically. Install a certificate trusted by Windows or explicitly set
`trust_server_certificate: true` only for a controlled test environment.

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

```sql
-- Inventory of database names only, not server administration:
GRANT VIEW ANY DATABASE TO [CORP\InventoryReader];
-- Separate mapped user, only within the selected database:
USE [ERP];
GRANT BACKUP DATABASE TO [BackupOperator];
```

Keep identity reports private. Failed probes omit driver messages. Supply
resolved protected Pillar credentials; this check does not validate SDB resolution.
