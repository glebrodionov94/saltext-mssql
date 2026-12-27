# Local SQL Server Audit

```bash
salt-call --local win_mssql_audit.inventory instance_name=MSSQLSERVER
salt-call --local win_mssql_audit.manage name=Trail target=C:/Audit test=True
```

Identify items by `(instance_name, scope, database, name)` with exact catalog
spelling. `audit` and `server` use a null database. `database` specifications
require an existing user database. The audit GUID links specifications to
their target. Inventory includes configured `enabled` and audit runtime status,
not audit records. A successful read does not prove event delivery.

Use integrated sysadmin access and exclusive administration. All databases must
be online and readable to check references before dropping an audit. Changes
require SQL Server 2017+ Standard, Developer or Enterprise. Only FILE destinations
are managed. Pre-create a protected local directory, grant SQL Server service
account write access and check disk capacity and retention separately. The
Minion directory check cannot prove the service identity can write. New audits
use engine defaults for file size, rollover and failure handling. Event-log
destinations are inventory only. No directories or event-log settings are changed.

```yaml
Trail:
  win_mssql_audit.managed:
    - target: 'C:/Audit'
    - enabled: true

LoginEvents:
  win_mssql_audit.managed:
    - scope: server
    - target: Trail
    - actions: [FAILED_LOGIN_GROUP, SUCCESSFUL_LOGIN_GROUP]
    - require:
      - win_mssql_audit: Trail

SalesChanges:
  win_mssql_audit.managed:
    - scope: database
    - database: Sales
    - target: Trail
    - actions: [DATABASE_OBJECT_CHANGE_GROUP]
    - require:
      - win_mssql_audit: Trail
```

`present` creates missing resources but preserves existing settings. `managed`
compares the directory or audit reference, enabled flag and unordered group set.
Database groups: `DATABASE_OBJECT_ACCESS_GROUP`, `DATABASE_OBJECT_CHANGE_GROUP`,
`DATABASE_PRINCIPAL_CHANGE_GROUP`, `SCHEMA_OBJECT_ACCESS_GROUP`,
`SCHEMA_OBJECT_CHANGE_GROUP`. Server scope also accepts `AUDIT_CHANGE_GROUP`,
`FAILED_LOGIN_GROUP`, `SUCCESSFUL_LOGIN_GROUP`, `LOGOUT_GROUP`. Individual
actions and other groups are inventoried, not reconciled. One specification
per audit per scope; another name is never replaced implicitly.

Preview with `test=True`. Preview reads real dependencies: stage the parent
first if missing. Enabling a specification requires a started audit. Changes
to an existing destination, binding or group set, and disabling, require
`allow_change: true`. These can interrupt collection for all dependent resources.
Execution stops on failure. Inspect `changes.completed`, `changes.enabled`
(null if absent or unknown) and inventory before recovery. DDL is not atomic;
there is no automatic replay or rollback. Startup verification requires STARTED.

Remove specifications first. Apply only to explicitly owned resources:

```yaml
SalesChanges:
  win_mssql_audit.absent:
    - scope: database
    - database: Sales
    - allow_drop: true
LoginEvents:
  win_mssql_audit.absent:
    - scope: server
    - allow_drop: true
Trail:
  win_mssql_audit.absent:
    - allow_drop: true
    - require:
      - win_mssql_audit: SalesChanges
      - win_mssql_audit: LoginEvents
```

Removal never cascades to other specifications or deletes audit files. A
preview of the final drop refuses while specifications still exist.
