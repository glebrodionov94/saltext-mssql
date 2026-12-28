# Local SQL Server Audit

```bash
salt-call --local win_mssql_audit.inventory instance_name=MSSQLSERVER
salt-call --local win_mssql_audit.manage name=Trail settings='{"target":"C:/Audit"}' test=True
```

`inventory.items` separates `id` (name and scope kind), `scope` (instance and
optional database), `state` (observed catalog data) and `settings`. Pass the
latter as one mapping to `manage` with the same selectors. Inventory-only
objects have empty settings; never use their actions for replacement.
On an existing managed resource omitted fields are preserved. Creation defaults
`enabled` to true. Use explicit `enabled: true` to activate a disabled audit.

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
    - settings:
        target: 'C:/Audit'
        enabled: true

LoginEvents:
  win_mssql_audit.managed:
    - scope: server
    - settings:
        target: Trail
        actions: [FAILED_LOGIN_GROUP, SUCCESSFUL_LOGIN_GROUP]
    - require:
      - win_mssql_audit: Trail

SalesChanges:
  win_mssql_audit.managed:
    - scope: database
    - database: Sales
    - settings:
        target: Trail
        actions: [DATABASE_OBJECT_CHANGE_GROUP]
    - require:
      - win_mssql_audit: Trail
```

`present` creates missing resources but preserves existing settings. Even on
an existing object it validates the shape of explicit targets and action lists.
Omitting creation fields is valid for an existing object; `actions: []` is not.
Execution preview reports proposed old/new values in `plan` with `result: true`,
`status: planned` and empty `changes`. The state shows the same plan under
`changes` and returns `result: null`. A match is `noop`; `applied` and `partial`
report only verified changes. An `uncertain` result requires investigation. Compare `planned`,
`attempted`, `completed` and `verified` in `progress`: only `verified` includes
successful catalog readback. On `error.code: unknown_outcome` inspect the
actual resource before retrying. No filter expression is included.
 `managed`
compares the directory or audit reference, enabled flag and unordered group set.
Database groups: `DATABASE_OBJECT_ACCESS_GROUP`, `DATABASE_OBJECT_CHANGE_GROUP`,
`DATABASE_PRINCIPAL_CHANGE_GROUP`, `SCHEMA_OBJECT_ACCESS_GROUP`,
`SCHEMA_OBJECT_CHANGE_GROUP`. Server scope also accepts `AUDIT_CHANGE_GROUP`,
`FAILED_LOGIN_GROUP`, `SUCCESSFUL_LOGIN_GROUP`, `LOGOUT_GROUP`. Individual
actions and other groups are inventoried, not reconciled. One specification
per audit per scope; another name is never replaced implicitly.

Preview with `test=True`. Preview reads real dependencies: stage the parent
first if missing. Enabling a specification requires a started audit. Changes
to an existing destination, binding or full `actions` set, and disabling, require
`allow_change: true`. These can interrupt collection for all dependent resources.

Before changing an existing resource and after each DDL statement, the module
rechecks the catalog, including dependencies, audit identity, specification ID,
and the remaining plan. It checks queue, retention, reservation, failure policy
and filter for unexpected changes without returning the filter text. A failed
read, replacement or unexpected change stops subsequent steps. These checks do
not lock the resource: another writer could still change it between a read and
DDL. Keep exclusive access throughout the operation.

Inspect `progress.completed` (statements that returned without error, not proof
of the final state), `enabled`
(null if absent or unknown) and inventory before recovery. DDL is not atomic;
there is no automatic replay or rollback. Startup verification requires STARTED.

## Incremental specification groups

For an **existing disabled** server or database specification, use `add_groups`
and/or `remove_groups` instead of the full `actions` set. Use `managed` only,
set `enabled: false` explicitly and supply the exact current FILE audit name
as `target`. The parent may be stopped. This mode never creates, rebinds,
disables or enables anything. `allow_change` cannot override those checks.

```bash
salt-call --local win_mssql_audit.manage name=LoginEvents scope=server settings='{"target":"Trail","enabled":false}' add_groups='[LOGOUT_GROUP]' test=True
```

```yaml
SalesChanges:
  win_mssql_audit.managed:
    - scope: database
    - database: Sales
    - settings:
        target: Trail
        enabled: false
    - add_groups: [DATABASE_PRINCIPAL_CHANGE_GROUP]
    - remove_groups: [DATABASE_OBJECT_CHANGE_GROUP]
    - allow_remove: true
```

Each supplied list must be nonempty and use supported groups for its scope.
Overlapping lists, removing the last group and specifications with individual
actions are refused. Even preview requires literal `allow_remove: true` for
`remove_groups`. Unmentioned groups, including inventory-only groups, stay in
place. See `group_edits` for effective additions and removals. Execution requires
`confirm=True` outside preview; states handle this automatically. One ALTER is
followed by verification of the full group set, disabled state and audit GUID.
An unchanged repeat returns empty changes. Use exclusive administration; stop
and inspect inventory on verification failure.

## Removal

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
