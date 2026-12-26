# SqlServerDsc Porting Matrix

This matrix is the traceability contract for the complete 1.0.0 scope. It maps
upstream SqlServerDsc resource families to the intended `win_mssql` API.
Inspect upstream implementation code, schemas, examples, and tests before
declaring each row complete.

| Upstream resource family | Planned Salt API | Status |
|---|---|---|
| SqlAG | `win_mssql_ag.present/absent`, `win_mssql.ag_status` | Planned |
| SqlAGDatabase | `win_mssql_ag_database.present/absent` | Planned |
| SqlAGListener | `win_mssql_ag_listener.present/absent` | Planned |
| SqlAGReplica | `win_mssql_ag_replica.present/absent` | Planned |
| SqlAlwaysOnService | `win_mssql.always_on` | Planned |
| SqlWaitForAG | `win_mssql.wait_for_ag` | Planned |
| SqlAgentAlert | `win_mssql_agent_alert.present/absent` | Planned |
| SqlAgentFailsafe | `win_mssql_agent_failsafe.managed` | Planned |
| SqlAgentOperator | `win_mssql_agent_operator.present/absent` | Planned |
| SQL Agent Jobs / Steps / Schedules | `win_mssql_agent_job.*`, `win_mssql_agent_schedule.*` | Planned |
| SqlAlias | `win_mssql_alias.present/absent` | Planned |
| SqlConfiguration | `win_mssql_configuration.managed` | Planned |
| SqlDatabase | `win_mssql_database.present/absent/managed` | Initial implementation |
| SqlDatabaseDefaultLocation | `win_mssql_database_default_location.managed` | Planned |
| SqlDatabaseMail | `win_mssql_database_mail.managed` | Planned |
| SqlDatabaseObjectPermission | `win_mssql_database_object_permission.*` | Planned |
| SqlDatabasePermission | `win_mssql_database_permission.*` | Planned |
| SqlDatabaseRole | `win_mssql_database_role.*` | Planned |
| SqlDatabaseUser | `win_mssql_database_user.*` | Planned |
| SqlEndpoint | `win_mssql_endpoint.*` | Planned |
| SqlEndpointPermission | `win_mssql_endpoint_permission.*` | Planned |
| SqlLogin | `win_mssql_login.*` | Planned |
| SqlMaxDop | `win_mssql_maxdop.managed` | Planned |
| SqlMemory | `win_mssql_memory.managed` | Planned |
| SqlProtocol | `win_mssql_protocol.managed` | Planned |
| SqlProtocolTcpIp | `win_mssql_protocol_tcpip.managed` | Planned |
| SqlRS / SqlRSSetup | `win_mssql_reporting.*` | Planned |
| SqlReplication | `win_mssql_replication.*` | Planned |
| SqlRole | `win_mssql_role.*` | Planned |
| SqlScript | `win_mssql.execute` | Initial implementation |
| SqlScriptQuery | `win_mssql.query` | Initial implementation |
| SqlSecureConnection | `win_mssql_secure_connection.managed` | Planned |
| SqlServiceAccount | `win_mssql_service_account.managed` | Planned |
| SqlSetup | Excluded: installs SQL Server Database Engine | Excluded by design |
| SqlTraceFlag | `win_mssql_trace_flag.*` | Planned |
| SqlWindowsFirewall | `win_mssql_firewall.*` | Planned |
| Backup / Restore helpers | `win_mssql.backup_*`, `win_mssql_backup.*` | Planned |
| Native S3 connector | `win_mssql_backup.*` | Capability-gated; planned |

## Completion rule

A row is complete only when execution/state APIs, version and edition
capability checks, permission requirements, documentation, unit tests, and
integration tests are present. A placeholder, TODO, or untested wrapper does
not count as implementation.
