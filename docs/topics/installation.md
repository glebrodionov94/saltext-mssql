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

S3 backup and restore are available only when the installed SQL Server build
and edition provide Microsoft's native S3-compatible backup connector. The
extension does not upload local backup files with third-party tools. If native
support is absent, S3 operations return an explicit unsupported result.
