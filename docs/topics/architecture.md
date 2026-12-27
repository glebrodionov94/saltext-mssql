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
- Windows Integrated Authentication is the default.
- SQL Authentication is opt-in and credentials belong in Pillar/SDB.
- Windows services, registry, firewall, certificate store, and Failover Cluster operations use local Windows interfaces.
- S3 backup/restore is delegated to the SQL Server native S3-compatible backup connector only when supported by the installed build.
- No S3 SDK, CLI, uploader, or custom S3 protocol implementation is included.

## Resource ownership

Use the [pinned SqlServerDsc revision](../coverage/README.md) as a behavioral
reference, not a runtime dependency. Compare what Get reads, what Test treats
as drift and what Set changes. Salt uses native Python execution modules and
states, not DSC calls. The [porting matrix](feature-matrix.md) describes the
scope, not a promise of identical parameters or side effects.

- **Packages:** In a separate formula, use `pkg.installed` for the Database
  Engine and ODBC driver with validated Winrepo definitions. Keep `pkg.removed`
  in a separate, opt-in workflow. Do not remove an instance unless the uninstall
  command uniquely targets it; a package entry alone cannot distinguish
  side-by-side instances. A package preview does not provision SQL Server.
- **SQL settings:** The formula selects desired values. Let `win_mssql_*`
  states compare, apply and verify them. Give each setting one owner: use
  either `win_mssql_maxdop.managed` or `win_mssql_configuration.managed` for
  MAXDOP, and do not duplicate SQL port changes with registry states.
- **Restarts:** The formula schedules an approved restart and checks SQL
  readiness and active values afterwards. Do not restart on a generic `watch`:
  a [static option](configuration.md) can still require a restart on a repeat
  with empty `changes`. Leave clustered services to the cluster owner.

Existing service controls and the [standalone report server installer](distribution-reporting.md)
remain available. Do not combine them with another state managing the same
service or package. Before switching owners, verify the replacement's safeguards
and keep the previous owner disabled unless rolling back.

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
