# SQL Server TLS, service accounts and Windows Firewall

These states run on a Windows Minion with Windows PowerShell 5.1. They use
the local machine certificate store, registry, SQL WMI provider and NetSecurity.
No DSC installation, SQL installation media, ODBC login or remote session is
required. Changes require an elevated Minion. TLS and account operations
require a discovered standalone SQL Server 2012 or later instance. Failover
cluster instances are excluded.

Start with `test=True`. A preview reads current settings, including prerequisites,
without calling a setter. Direct execution module writes require `confirm=True`.
The module checks the snapshot a second time before writing, then reads back
the configuration. Investigate verification failures before retrying. A
completed write may already have taken effect.

## Certificate binding

Use the instance name as `name`. Replace the example value with the thumbprint
of a certificate already installed in LocalMachine/My.

```yaml
erp_sql_tls:
  win_mssql_secure_connection.managed:
    - name: ERP
    - thumbprint: 'abcdef0123456789abcdef0123456789abcdef01'
    - force_encryption: true
    - dns_names:
      - sql01.example.org
      - erp-listener.example.org
    - grant_key_read: false
```

The provider checks the validity period, Server Authentication EKU, RSA
machine CSP private key with AT_KEYEXCHANGE and compatible key usage when
present. DNS checks require the local hostname or FQDN and each additional
name specified in the state. Use exact names. Independently validate the
certificate chain and all client connection names, including the Minion's
local ODBC connection, before restarting.

The provider reads the engine identity from Windows. It looks for a Read
allow entry for the account or an enabled unrestricted service SID and
rejects matching deny entries. This check does not evaluate arbitrary group
membership. Preconfigure key access or explicitly set `grant_key_read: true`
to add Read for the current service identity. A granted ACL remains in place
after unbinding or a subsequent binding failure. The state never deletes a
certificate. Strict encryption configurations are left untouched.

Forced encryption defaults to true. Setting it to false requires
`allow_disable: true`. The same opt-in is required by
`win_mssql_secure_connection.absent`, which clears the explicit certificate
binding and disables forced encryption. Binding changes report
`restart_required: true`. The module does not restart SQL Server or test a
live TLS handshake.

## Service identities

Use the service type as `name`. Supported types are `DatabaseEngine`,
`SQLServerAgent`, `Search` (Full-Text Filter Daemon Launcher) and
`SQLServerBrowser`. Browser is shared by the host. Choose one configuration
per service.

```yaml
erp_engine_gmsa:
  win_mssql_service_account.managed:
    - name: DatabaseEngine
    - instance_name: ERP
    - account: 'EXAMPLE\erpengine$'

erp_agent_virtual:
  win_mssql_service_account.managed:
    - name: SQLServerAgent
    - instance_name: ERP
    - account: 'NT SERVICE\SQLAgent$ERP'
```

Prepare the gMSA in Active Directory and authorize the host beforehand.
The provider checks for SQL Server 2014 or later and Windows Server 2012 R2
or later for gMSAs. Virtual account names must match the installed service.
Before changing an engine identity with a bound certificate, grant the new
identity or service SID Read on the key. Check database, backup and other
filesystem permissions separately.

For a regular domain account, configure a protected Pillar profile on
the target Minion. The profile's account must match the requested identity.

```sls
win_mssql:
  security:
    service_accounts:
      reporting_agent:
        account: 'EXAMPLE\svc_reports'
        password: 'sdb://vault/secret/sql/reports_agent'
```

Reference the profile by name in the SLS file.

```yaml
reporting_agent_identity:
  win_mssql_service_account.managed:
    - name: SQLServerAgent
    - instance_name: REPORTS
    - account: 'EXAMPLE\svc_reports'
    - password_profile: reporting_agent
```

Passwords are passed to the local SQL WMI setter over the subprocess input
stream. They are excluded from command arguments, process environment and
state changes. A preview of a change resolves the profile without sending
the password to PowerShell. A matching identity skips secret lookup.
Use `force: true` only during an intentional password refresh. It invokes
the setter on every run. Remove the option after rotation.

A successful change verifies the configured service identity. Windows does
not expose the configured password for comparison. Schedule a controlled
restart and verify service startup separately.

## Windows Firewall

Use a unique rule ID per host. The state manages an inbound allow rule in
the local PersistentStore with a `saltext-mssql-` name prefix and an ownership
marker. Traffic is restricted to the specified Windows service, port,
profiles and remote addresses. A rule for Browser is independent of the
Database Engine rule.

```yaml
erp_sql_clients:
  win_mssql_firewall.present:
    - name: erp-engine
    - instance_name: ERP
    - feature: SQLENGINE
    - port: 51433
    - profiles: [Domain]
    - remote_addresses:
      - 192.0.2.0/24
      - '2001:db8:20::/64'

sql_browser_clients:
  win_mssql_firewall.present:
    - name: host-browser
    - feature: BROWSER
    - remote_addresses: [192.0.2.12]
```

| Feature | Service | Port |
| --- | --- | --- |
| SQLENGINE | Database Engine | TCP 1433 for the default instance |
| AS | Analysis Services | TCP 2383 for the default instance |
| BROWSER | SQL Browser | UDP 1434 |

Specify a fixed TCP port for named instances. The state does not configure
listeners or discover dynamic ports. Remote addresses must be explicit IPs
or CIDRs. The default profile is Domain. An unrestricted source requires
both `remote_addresses: [Any]` and `allow_any: true`. The state rejects
wildcard rule IDs. Removal requires `win_mssql_firewall.absent` with
`allow_drop: true`. Check effective Group Policy and connectivity separately.
Reporting Services and Integration Services firewall rules are outside this scope.

## Inspection and testing

```powershell
salt-call --local win_mssql_host.secure_connection_info instance_name=ERP
salt-call --local win_mssql_host.service_account_info SQLServerAgent instance_name=ERP
salt-call --local win_mssql_host.firewall_info erp-engine
python -m unittest tests.integration.states.test_win_mssql_host
```

The Windows parser test requires no SQL instance. On an isolated Windows
test host, set `SALTEXT_MSSQL_HOST_TEST_INSTANCE` for inspection and account
preview. Set `SALTEXT_MSSQL_HOST_TEST_CERT` to an installed thumbprint for a
TLS preview. Set `SALTEXT_MSSQL_HOST_TEST_FIREWALL_PORT` to an unused TCP port
to create, modify and remove a temporary Domain rule for the documentation
address 192.0.2.1. The tests never change service accounts or certificate bindings.

## References

- [Reviewed SqlServerDsc resources](https://github.com/dsccommunity/SqlServerDsc/tree/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/source/DSCResources)
- [SQL Server certificate requirements](https://learn.microsoft.com/en-us/sql/database-engine/configure-windows/certificate-requirements)
- [SetServiceAccount in the SQL WMI provider](https://learn.microsoft.com/en-us/sql/relational-databases/wmi-provider-configuration-classes/sqlservice-class/setserviceaccount-method-sqlservice-class)
- [SQL Server service permissions](https://learn.microsoft.com/en-us/sql/database-engine/configure-windows/configure-windows-service-accounts-and-permissions)
- [New-NetFirewallRule](https://learn.microsoft.com/en-us/powershell/module/netsecurity/new-netfirewallrule)
