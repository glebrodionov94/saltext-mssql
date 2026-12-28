# Always On availability groups

Use a Windows Minion on each SQL Server host. Apply the stages separately,
targeting the current primary or secondary as indicated. Check roles again
after a failover. Each Minion connects to its own instance through ODBC.
Replica names and endpoint URLs describe the topology and never select a remote connection.

This initial implementation targets regular Windows Server Failover Clustering
(WSFC) groups. Prepare the cluster, quorum, DNS and computer object permissions,
SQL service logins, network routes, firewall rules and local ODBC trust first.
It does not install SQL Server, trigger failovers, restart services or copy databases.

## 1. Configure each instance

Set `instance_name` separately from the Salt ID. The local SQL Server WMI provider
and Windows PowerShell are required. Changes require local Administrator rights.
Enabling Always On requires the local cluster service to be running.

```yaml
enable_hadr:
  win_mssql_always_on.managed:
    - instance_name: MSSQLSERVER
    - enabled: true
```

Check `salt-call --local win_mssql.always_on` on each host. When
`item.state.restart_required` is true, schedule a controlled SQL Server restart and
verify that both `configured` and `active` are true before creating the group.
Disabling requires `allow_disable: true` and no local availability groups.

## 2. Prepare endpoints on both hosts

The example runs on SQL01. On SQL02, change the principal to the SQL01
service account. The principal must already have a login. Reuse the name of
any existing database mirroring endpoint and verify its authentication and
encryption settings separately.

```yaml
local_hadr_endpoint:
  win_mssql_endpoint.present:
    - name: HADR
    - settings:
        port: 5022
        state: STARTED

partner_access:
  win_mssql_endpoint_permission.present:
    - name: HADR
    - principal: 'EXAMPLE\svc_sql02'
    - require:
      - win_mssql_endpoint: local_hadr_endpoint
```

New endpoints default to all local addresses, Windows Negotiate authentication
and required AES encryption. The default type is `DatabaseMirroring` with role
`ALL` and port 5022. For Service Broker, use `endpoint_type: ServiceBroker`
(default port 4022) and optional `forwarding` and `forwarding_size` in MB.
Use the exact catalog name, including case. An explicit null `endpoint_type`
is invalid. Stopping, disabling or rebinding an existing endpoint requires
`allow_disruption: true`. To remove a running endpoint, first stop it in a
separate operation and verify the result, then use `win_mssql_endpoint.absent`
with the same type and `allow_drop: true`.

Even with these flags, disruptive changes and removal are refused when local
availability groups, AG database membership or database mirroring depend on
the mirroring endpoint, or when Service Broker connections are visible for
a Broker endpoint. Broker management requires access to
`sys.dm_broker_connections`. These checks cannot identify idle remote clients
or guarantee that offline databases expose their mirroring metadata. Arrange
exclusive maintenance and verify remote dependencies independently.

The ALTER and DROP batches recheck the endpoint ID, name, owner, type, state
and binding before DDL. ALTER readback checks the original ID and unmanaged
settings; DROP readback checks both name and ID. These autocommit checks do
not lock out concurrent administrators. If verification fails, inspect the
catalog before retrying.

## 3. Define the group and partner on SQL01

Use the partner's SQL Server instance name as the replica name, including
the instance suffix for a named instance. The local endpoint port must match
a running mirroring endpoint. Use DNS names resolvable by both partners.

```yaml
sales_group:
  win_mssql_ag.present:
    - name: SalesAG
    - settings:
        endpoint_url: TCP://sql01.example.org:5022
        availability_mode: SYNCHRONOUS_COMMIT
        failover_mode: MANUAL
        failure_condition_level: 3
        health_check_timeout: 30000

sales_partner:
  win_mssql_ag_replica.present:
    - name: SQL02
    - group: SalesAG
    - settings:
        endpoint_url: TCP://sql02.example.org:5022
        availability_mode: SYNCHRONOUS_COMMIT
        failover_mode: MANUAL
    - require:
      - win_mssql_ag: sales_group
```

New replicas default to synchronous commit and manual failover. Explicit
`seeding_mode` requires SQL Server 2016 or later and defaults to `MANUAL` on
creation there. Selecting `AUTOMATIC` does not grant CREATE ANY DATABASE.
Automatic failover requires synchronous commit. SQL Server Standard defaults
to Basic groups on supported versions (2016 or later), with up to two replicas
and one database. Distributed, contained and non-WSFC groups are outside scope.

## 4. Join SQL02

Without a role, `ready` waits for cluster visibility. With a role it checks
the local replica. Neither check guarantees synchronization or database health.
The default is 30 checks at five-second intervals. Test mode checks once.

```yaml
sales_visible:
  win_mssql_ag.ready:
    - name: SalesAG
    - retry_count: 30
    - retry_interval: 5

sales_join:
  win_mssql_ag.joined:
    - name: SalesAG
    - require:
      - win_mssql_ag: sales_visible

sales_secondary:
  win_mssql_ag.ready:
    - name: SalesAG
    - role: SECONDARY
    - require:
      - win_mssql_ag: sales_join
```

## 5. Add a database on the primary and join on the secondary

On SQL01 prepare an online read-write user database with FULL recovery,
AUTO_CLOSE off and a full backup. Then add it to the group.

```yaml
sales_add_database:
  win_mssql_ag_database.present:
    - name: Sales
    - group: SalesAG
```

For manual seeding, restore the compatible full backup and subsequent log
backups on SQL02 WITH NORECOVERY. Once the database is in RESTORING state,
run the following on SQL02.

```yaml
sales_join_database:
  win_mssql_ag_database.joined:
    - name: Sales
    - group: SalesAG
```

## 6. Configure a listener on the primary

Replace the example networks with addresses reserved for the listener.
Static addresses are additive. Existing addresses are retained. Changing
a mask in place or switching between static and DHCP is rejected.
For a new DHCP listener use `dhcp: true` and omit `addresses`.

```yaml
sales_listener:
  win_mssql_ag_listener.present:
    - name: sales-sql
    - group: SalesAG
    - settings:
        port: 1433
        addresses:
          - 192.0.2.10/24
          - 198.51.100.10/255.255.255.0
```

## Inspection and safeguards

Read `item.id` and `item.scope` for selectors and `item.state` for observations.
An absent resource has `exists: false, item: null`. In execution a successful
preview returns `result: true`, `status: planned`, `plan` with old/new pairs
and `changes: {}`. A match returns `status: noop`; `applied` reports verified
changes. `partial` reports only verified work; `uncertain` requires inspection.
Salt maps a nonempty plan to `result: null` and shows it under `changes`.
The wait-only `ready` state previews a wait, not a change of SQL role.

`win_mssql_ha.info` reports **local** visibility. For a replica, database or
listener check `parent_exists` as well as `exists`: a missing local parent is
not evidence of cluster-wide absence. An incomplete result set fails the read.
On supported objects pass `item.settings` as `settings` to `win_mssql_ha.manage`
with the same selectors and `test=True`. Group settings include the local
replica; pre-2016 settings omit seeding mode. DHCP settings omit addresses.
Use `settings.state` for endpoint lifecycle in both interfaces. Membership has no
settings. The role and all other prerequisites still apply.

`win_mssql_ag.ready` validates both retry arguments as integers from 1 to 3600
before limiting preview to one probe. `restart_required` reports the current
configuration/runtime mismatch. `restart_required_after` predicts the mismatch
if the requested Always On setting were applied without a restart.

Use exclusive administration. Before each AG statement the provider checks
identity, role and the remaining plan, then guards existing IDs in the SQL
batch. These checks are not a lock. Readback must retain earlier static IPs,
even on port-only changes. Execution `progress` lists `planned`, `attempted`,
`completed` and `verified` statement numbers starting at one. Only the last
list proves readback. `delta` is the plan, not proof of rollback on failure.

```powershell
salt-call --local win_mssql_ha.info group SalesAG
salt-call --local win_mssql_ha.info replica SQL02 group=SalesAG
salt-call --local win_mssql_ha.info database Sales group=SalesAG
salt-call --local win_mssql_ha.info listener sales-sql group=SalesAG
salt-call --local win_mssql.wait_for_ag SalesAG role=PRIMARY retry_count=1
salt-call --local win_mssql.ag_status
```

- Use `test=True` to preview a state against existing prerequisites. Preview
  does not create missing parents for later states. Direct execution module
  writes require `confirm=True`. Unspecified optional settings are preserved on updates.
- Every HA `absent` state requires `allow_drop: true`. Database removal
  removes membership only. Dropping the group affects all replicas.
- DDL runs in autocommit. The module rechecks the primary role before each
  primary-only statement and polls metadata up to six times after a write.
  On failure check `progress.verified` and `error.stage`. Inspect the current
  topology before retrying. Verification never repeats a write.
- The module checks VIEW SERVER STATE and VIEW ANY DEFINITION. Additional
  DMV permissions may be required on newer SQL Server versions. For endpoint
  changes the module checks CREATE ENDPOINT or ALTER ANY ENDPOINT as appropriate.
  Creating groups requires sysadmin. Other group changes require sysadmin or
  both ALTER ANY AVAILABILITY GROUP and ALTER ANY DATABASE. SQL Server enforces
  any additional rights for the specific operation.

## Windows integration tests

Use a dedicated test instance. Set `SALTEXT_MSSQL_HA_TEST_INSTANCE` to
enable WMI inspection and run
`python -m unittest tests.integration.states.test_win_mssql_ha`.
Additional environment variables enable independent cases.

| Variable suffix after `SALTEXT_MSSQL_HA_TEST_` | Test |
| --- | --- |
| `ENDPOINT_PORT` | Create and remove a stopped endpoint on a free port. Requires no existing mirroring endpoint. |
| `URL` | Create, update and remove a temporary empty group using an existing running endpoint on WSFC. |
| `GROUP` | Inspect an existing group. Optionally set `REPLICA`, `DATABASE` and `LISTENER` to inspect its members. |

The implementation follows the [SqlServerDsc resources](https://github.com/dsccommunity/SqlServerDsc/tree/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/source/DSCResources)
and uses SQL Server [endpoint](https://learn.microsoft.com/en-us/sql/t-sql/statements/create-endpoint-transact-sql),
[group creation](https://learn.microsoft.com/en-us/sql/t-sql/statements/create-availability-group-transact-sql)
and [group alteration](https://learn.microsoft.com/en-us/sql/t-sql/statements/alter-availability-group-transact-sql) statements.
