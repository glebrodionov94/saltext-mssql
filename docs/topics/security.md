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
      password: __SDB__vault:secret:sql/salt_mssql
  security:
    sql_logins:
      reporting_app:
        password: __SDB__vault:secret:sql/reporting_app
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
