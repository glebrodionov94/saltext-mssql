# Architecture

## Execution model

`saltext-mssql` is a Windows-only Salt Extension. The Salt Minion and the SQL
Server Database Engine it manages must run on the same Windows host.

The Salt Master sends Salt jobs and aggregates Minion results. It never opens a
SQL connection. A Minion discovers local SQL instances through the Windows
registry and connects locally using Microsoft ODBC Driver 18 or 17.

## Boundaries

- No SQL Server Database Engine installation, upgrade, patch, repair, or removal.
- No remote SQL Server connections or PowerShell Remoting.
- No PowerShell DSC or SqlServerDsc runtime dependency.
- Windows Integrated Authentication is the default.
- SQL Authentication is opt-in and credentials belong in Pillar/SDB.
- Windows services, registry, firewall, certificate store, and Failover Cluster operations use local Windows interfaces.
- S3 backup/restore is delegated to the SQL Server native S3-compatible backup connector only when supported by the installed build.
- No S3 SDK, CLI, uploader, or custom S3 protocol implementation is included.

## Salt loader naming

The Python namespace is `saltext.mssql`. Public loader names use the explicit
`win_mssql` prefix: Execution `win_mssql.*`; States `win_mssql_*.<state>`;
Beacons `win_mssql_*`; Grains, Runners, and Returners use `win_mssql`.

## Connection security

The execution module never accepts a remote server name. The instance name is
resolved to `localhost` or `localhost\\INSTANCE`. ODBC encryption is enabled
by default and certificate validation is not disabled automatically.

The Minion process identity is used for Windows Integrated Authentication.
Grant the service identity only the SQL permissions required by configured
operations. Do not grant sysadmin solely for inventory.

## Capability detection

Every version- and edition-specific feature must check the actual server
version, edition, feature state, and permissions before attempting a change.
Unsupported native S3 backup returns an explicit unsupported result. It never
falls back to an external S3 client.
