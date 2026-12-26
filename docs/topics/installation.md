# Installation and prerequisites

## Platform

- Windows Minion on the same host as the SQL Server instance.
- Remote SQL Server management is intentionally unsupported.
- Python 3.11 or newer, subject to the selected Salt release compatibility.

## Microsoft prerequisites

Install Microsoft ODBC Driver 18 for SQL Server (preferred) or ODBC Driver 17
on the Windows host. The extension does not install SQL Server or its ODBC
driver.

The Salt Minion service identity must be granted the SQL permissions required
for the operations it performs. Windows Integrated Authentication is the
default.

## Install

```powershell
py -m pip install saltext.mssql
salt-call --local win_mssql.discover
salt-call --local win_mssql.inventory
```

## Pillar example

```yaml
win_mssql:
  instances:
    MSSQLSERVER:
      authentication: windows
      driver: ODBC Driver 18 for SQL Server
      trust_server_certificate: false
```

SQL Authentication is supported only as an explicit alternative. Store its
credentials in protected Pillar/SDB data; never put passwords in Grains or
committed configuration files.

## Native S3 limitation

S3 backup and restore use only Microsoft's native S3-compatible connector:

- SQL Server 2022 (16.x) and later are required.
- Express and Express with Advanced Services do not support native S3 backup.
- SQL Server 2022 supports Enterprise, Standard, Web, Developer, and Evaluation editions.
- SQL Server 2025 edition support is capability-gated; Express remains unsupported.
- The S3 endpoint must use HTTPS and a certificate trusted by the Windows host.
- The bucket and S3 access key must already exist; SQL Server cannot create buckets.
- The S3 credential uses identity `S3 Access Key` and a secret in the form
  `AccessKeyID:SecretKeyID`. Keys must satisfy Microsoft's character restrictions.
- S3 URLs are limited to 259 characters and credential names to 128 UTF-16 characters.
- S3 object deletion/retention is not managed by this extension. SQL Server's
  native S3 connector does not provide an object lifecycle management API.

The extension never uploads a local backup file with a third-party tool. If the
installed version or edition lacks native support, S3 operations return an
explicit unsupported result. See the [Microsoft S3 backup documentation](https://learn.microsoft.com/en-us/sql/relational-databases/backup-restore/sql-server-backup-to-url-s3-compatible-object-storage?view=sql-server-ver17).
