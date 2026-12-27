# Read-only instance diagnostics

Run only on the local Windows SQL host. No state or maintenance action is
required. The commands below inspect SQL metadata, not user tables. A failed
read is not an empty inventory. Grant only the permissions documented for
the selected command and SQL version. Many DMVs require VIEW SERVER STATE on
SQL Server 2019; SQL Server 2022 and later split performance and security rights.

## Instance and configuration

```bash
salt-call --local win_mssql.server_info detailed=True
salt-call --local win_mssql_memory.info
salt-call --local win_mssql_maxdop.info
salt-call --local win_mssql_tempdb.info
salt-call --local win_mssql_configuration.pending
salt-call --local win_mssql_configuration.diff options='{"max degree of parallelism": 4}'
```

Without `detailed=True` the server response retains its original shape.
An unavailable server property can be null. Distinguish configured memory limits
(MB) from process and OS measurements (KB). MAXDOP advice uses the existing
sizing planner and is never applied. Tempdb initial sizes can differ from live
sizes; data file usage is not log usage. Pending separates restart, dynamic
and unknown values. For `diff`, check `result` before `compliant`. Only supplied
options are compared; differences are not permission to change configuration.

## Activity and storage

```bash
salt-call --local win_mssql_session.list active_only=True limit=50
salt-call --local win_mssql_session.summary
salt-call --local win_mssql_storage.volumes
salt-call --local win_mssql_agent.job_list include_steps=True include_schedules=True include_history=True history_limit=5
salt-call --local win_mssql_log.errors hours=24 limit=50
salt-call --local win_mssql_network.listeners
```

Sessions exclude the observation connection and default to user sessions.
Summary counts each session once, independently of list limits. Activity changes
between calls. Volume counts refer to ROWS and LOG files; inspect
`unavailable_file_count`. Logical allocation is not physical disk consumption.
Agent reads require msdb access. Details are read in bulk, not once per job;
job metadata can change between queries. No job commands or messages are returned.
Listeners describe observed TCP endpoints, not firewall reachability.

Error diagnostics cover **only English numeric headers in the current engine
log**, not archived or localized messages. A limit bounds output, not the
server-side log scan. No matches does not prove health. Protect Salt returns:
logins, programs, hosts, paths and network addresses can identify infrastructure.
