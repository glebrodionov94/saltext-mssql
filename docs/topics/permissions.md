# Direct SQL Server permissions

These states manage one principal and one securable per call. They inspect
explicit rows in `sys.server_permissions` or `sys.database_permissions`.
A login can still have effective access through a role, ownership or another
scope after a direct grant is revoked. None of these states adds a role member,
creates a user or starts an endpoint.

## List direct permissions

```bash
salt-call --local win_mssql_permission.list
salt-call --local win_mssql_permission.list instance_name=DEV database=ERP
salt-call --local win_mssql_permission.list database=ERP principal=Reports
```

Omit `database` for server permissions only. Supply one database name (even
`master`) for database permissions only. `principal` filters the grantee by
name using SQL equality under the catalog collation, not a wildcard pattern.
The module binds this value and reads the permission and principal catalogs
in one query after two version and visibility checks. It reads no user data.

A successful result includes `scope` (`server` or `database`), `database`
(null for server scope), `visibility: visible_only` and an `items` list.
Each item splits its native row between `id` (class, IDs and permission name)
and `state` (descriptions, names and state code). `scope` has the instance
and database. These per-grantor catalog rows are not policy targets; their
`settings` is null. The two mappings together preserve `class`, `class_desc`, `major_id`, `minor_id`,
`grantee_principal_id`, `grantee_name`, `grantor_principal_id`, `grantor_name`,
`permission_name`, `state` and `state_desc`. States include grant (`G`), grant
with grant option (`W`), deny (`D`) and recorded revoke exceptions (`R`),
not a history of revocations. For `OBJECT_OR_COLUMN`, a nonzero `minor_id`
identifies a column. The list does not expand roles or compute effective rights.

The visibility check requires `VIEW ANY DEFINITION` on the server or
`VIEW DEFINITION` on the database. On SQL Server 2022 and later it checks
`VIEW ANY SECURITY DEFINITION` or `VIEW SECURITY DEFINITION` respectively.
A failed check returns `result: false`, not an empty inventory. Metadata can
still be filtered: names may be null, and an empty list proves neither that
a principal exists nor that it has no rights.

## Examples

The following SLS assumes the principals and targets already exist. Set
`instance_name` in each state when using a named local instance.

```yaml
monitor_sql:
  win_mssql_permission.managed:
    - name: MonitoringRole
    - settings:
        grant: [ViewServerState]

reporting_database:
  win_mssql_database_permission.managed:
    - name: Reports
    - database: ERP
    - settings:
        grant: [CONNECT]
        deny: [CREATE TABLE]

reporting_schema:
  win_mssql_database_object_permission.managed:
    - name: Reports
    - database: ERP
    - schema_name: reporting
    - object_type: Schema
    - settings:
        grant: [SELECT]

reporting_procedure:
  win_mssql_database_object_permission.managed:
    - name: Reports
    - database: ERP
    - schema_name: reporting
    - object_type: StoredProcedure
    - object_name: RefreshSummary
    - settings:
        grant: [EXECUTE]

mirror_connect:
  win_mssql_endpoint_permission.present:
    - name: Hadr_endpoint
    - principal: 'CONTOSO\sql_service'
```

Save as `sql_permissions.sls` and review the plan before applying.

```powershell
salt-call --local state.apply sql_permissions test=True
salt-call --local state.apply sql_permissions
salt-call --local state.apply sql_permissions
salt-call --local win_mssql_permission.info Reports database database=ERP
salt-call --local win_mssql_permission.info Reports object database=ERP schema_name=reporting object_name=RefreshSummary
```

The execution function `win_mssql_permission.manage` takes the same arguments
as `info` except `include_settings`, plus the policy below. Supply `test=True` to preview or `confirm=True`
to apply. Scope is one of `server`, `database`, `schema`, `object` or `endpoint`.
Use separate unquoted names for each identifier, including names with dots.
For the object state use `Schema` without `object_name`, or specify `Table`,
`View` or `StoredProcedure` and an object name. The type must match the catalog.

`info` returns `exists: true` for a resolved target even with no direct permissions.
Read `item.state.permissions` and `item.state.column_exceptions`. Request
`include_settings=True` for a reusable policy and `item.state.unmanaged`.
When `item.settings` is not null, pass
`**item["id"], **item["scope"], settings=item["settings"], test=True` to `manage` to
preview the same direct policy. Groups contain only manageable permissions;
for example, endpoint rights other than CONNECT stay in `unmanaged`. Column
exceptions remain separate. No usable permissions means `settings: null`, not
an instruction to clear anything. No projection sets exact or removal flags.

## Policy and removal

| SqlServerDsc concept | Salt behavior |
|---|---|
| PermissionToInclude | By default, only entries in `settings` change. Use `grant`, `deny` and `grant_with_grant` lists. |
| PermissionToExclude | `exclude` removes only a matching direct state. Excluding a grant leaves a deny in place. |
| Permission | `exact: true` requires all three lists and `allow_revoke: true`. Any omitted direct permission at this scope is revoked. |
| Force | `allow_cascade: true` permits changing an existing grant with delegation. SQL Server can revoke downstream grants and denies held by other principals. |

Group keys must use the exact lower-case spelling shown above. Permission
names can use SQL spelling (`VIEW SERVER STATE`) or the equivalent compact
spelling (`ViewServerState`). Permission keywords are resolved against
`sys.fn_builtin_permissions` on the target engine. Unknown or conflicting
entries fail before any change. An empty policy without exact mode is invalid.

For every scope, omit groups you do not want to manage. In the default
mode, each supplied list in `settings` or `exclude` must contain at least
one name. For example, `settings: {grant: [SELECT], deny: []}` fails
without granting SELECT. Omit `deny` to leave unrelated denies alone.
In exact mode, `deny: []` instead requests removal of all direct database
denies for that principal. The usual revocation and cascade guards still apply.

The example below removes a direct UPDATE grant while preserving an existing
DENY or GRANT WITH GRANT OPTION for UPDATE. Run this as a separate SLS.

```yaml
remove_reporting_update:
  win_mssql_database_permission.managed:
    - name: Reports
    - database: ERP
    - exclude:
        grant: [UPDATE]
    - allow_revoke: true
```

Use `settings: {revoke: [UPDATE]}` with `allow_revoke: true` to remove any
direct state for UPDATE, including a deny. Removing a deny can restore access.
Changing a delegated grant to an ordinary grant revokes the grant option only.
Cascade is disabled by default. A preview shows direct changes only and does
not enumerate downstream principals.

For an endpoint, `name` is the endpoint and `principal` is a login or server role.
The endpoint state manages CONNECT only. `present` preserves an existing grant
with delegation. `absent` requires `allow_revoke: true` to remove a grant and
leaves a direct deny intact.

## Checks and boundaries

- Use local Windows SQL Server 2012 or later. The module checks the engine and
  resolves the target and principal before reading direct permissions. Use the
  exact catalog spelling of the principal, database, schema, object and endpoint,
  including case, even on a case-insensitive instance. `info`, preview and apply
  fail on missing, ambiguous or mismatched identities rather than interpreting
  them as an empty permission set. Catalog IDs must be integers; the database
  role `public` can have principal ID zero. Server and database permissions use
  major ID zero by design.
- Permission rows must identify the resolved class, securable and grantee and
  include a valid grantor and minor ID. The module rechecks the target and
  principal (including type, SID and creation time) before each `GRANT`, `DENY` or `REVOKE` and again before commit.
  If an identity changes, the state stops and rolls back any earlier statements
  in that transaction. Avoid concurrent changes to the same principals or targets;
  the checks do not lock out other administrators.
- The Minion needs permission to inspect security metadata. The module checks
  VIEW ANY DEFINITION for server scopes or VIEW DEFINITION on the database.
  On SQL Server 2022 and later it checks VIEW ANY SECURITY DEFINITION or
  VIEW SECURITY DEFINITION respectively.
- Write preflight accepts CONTROL on the target, CONTROL SERVER at server scope,
  or ALTER ANY ENDPOINT for endpoints. For additive grants it also recognizes a
  direct grant option held by the executing principal on the same target.
  Other delegated authorization paths may fail preflight. SQL Server enforces
  the final authorization decision.
- Column permissions are outside the managed set. If an affected permission
  has a column exception, the state refuses that change. Multiple grantors
  for a single direct permission also stop the operation.
- Each changing state verifies the principal, target, direct permission set
  and column exceptions before committing its transaction. A pre-commit failure
  attempts rollback. Earlier successful states are separate transactions.
- `manage` returns `status: planned`, `result: true`, `plan` and empty `changes`
  for a changing preview. Only verified, committed changes go into `changes`.
  State reports a plan as `result: null` with the proposed changes. An unchanged
  repeat returns success and empty changes. Inspect `error.stage` on failure. A lost commit acknowledgement or failed rollback after submission
  yields `uncertain`, not proof of rollback. Inspect before retrying. `partial`
  preserves an acknowledged commit if closing the connection failed. State
  requires a boolean test flag and never treats integer zero as approval.

## Integration tests

Use an isolated Windows test instance with trusted TLS and integrated authentication.
The database test creates a temporary user without a login, a schema and three
objects in an existing user database. The optional server and endpoint tests use
new server roles with no members. Only use an existing test endpoint. The tests
remove their fixtures during cleanup.

```powershell
$env:SALTEXT_MSSQL_PERMISSION_TEST_INSTANCE = 'DSCSQLTEST'
$env:SALTEXT_MSSQL_PERMISSION_TEST_DATABASE = 'SaltTest'
# Optional server and endpoint cases
$env:SALTEXT_MSSQL_TEST_SERVER_PERMISSIONS = '1'
$env:SALTEXT_MSSQL_PERMISSION_TEST_ENDPOINT = 'TestMirror'
python -m pytest -q tests/integration/states/test_win_mssql_permission.py
```

## References

- SqlServerDsc [SqlPermission](https://github.com/dsccommunity/SqlServerDsc/blob/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/source/Classes/020.SqlPermission.ps1) and [SqlDatabasePermission](https://github.com/dsccommunity/SqlServerDsc/blob/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/source/Classes/020.SqlDatabasePermission.ps1)
- SqlServerDsc [SqlDatabaseObjectPermission](https://github.com/dsccommunity/SqlServerDsc/tree/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/source/DSCResources/DSC_SqlDatabaseObjectPermission) and [SqlEndpointPermission](https://github.com/dsccommunity/SqlServerDsc/tree/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/source/DSCResources/DSC_SqlEndpointPermission)
- Microsoft Learn [built-in permissions](https://learn.microsoft.com/en-us/sql/relational-databases/system-functions/sys-fn-builtin-permissions-transact-sql), [database permissions](https://learn.microsoft.com/en-us/sql/relational-databases/system-catalog-views/sys-database-permissions-transact-sql), [server permissions](https://learn.microsoft.com/en-us/sql/relational-databases/system-catalog-views/sys-server-permissions-transact-sql) and [REVOKE](https://learn.microsoft.com/en-us/sql/t-sql/statements/revoke-transact-sql)
