"""Inspect and manage explicit SQL Server permissions on the local Windows Minion."""

from contextlib import closing

from saltext.mssql.utils import _permissions as perms
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_permission"
__func_alias__ = {"list_": "list"}


def __virtual__():
    if not is_windows():
        return False, "win_mssql_permission requires a Windows Minion"
    return __virtualname__


def list_(database=None, instance_name="MSSQLSERVER", principal=None):
    """
    Return ``result`` and visible direct ``permissions``, not effective rights.

    Omit ``database`` for server permissions or name one database. The optional
    ``principal`` filters the grantee. An empty list does not prove absence.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_permission.list database=ERP principal=Reports
    """
    try:
        scope = "server" if database is None else "database"
        # Target requires a name for validation; only the caller's filter reaches SQL.
        target = perms.Target(scope, "public" if principal is None else principal, database)
        with closing(connect(instance_name, __pillar__, 10, database or "master")) as conn:
            try:
                perms.check_visibility(conn, target)
            except PermissionError:
                return {"result": False, "error": "Insufficient permission metadata visibility"}
            sql = f"""SELECT p.class, p.class_desc, p.major_id, p.minor_id,
                            p.grantee_principal_id, grantee.name AS grantee_name,
                            p.grantor_principal_id, grantor.name AS grantor_name,
                            p.permission_name, p.state, p.state_desc
                     FROM {target.catalog} AS p
                     LEFT JOIN sys.{scope}_principals AS grantee
                       ON grantee.principal_id = p.grantee_principal_id
                     LEFT JOIN sys.{scope}_principals AS grantor
                       ON grantor.principal_id = p.grantor_principal_id"""
            params = ()
            if principal is not None:
                sql += " WHERE grantee.name = ?"
                params = (principal,)
            sql += """ ORDER BY p.grantee_principal_id, p.class, p.major_id, p.minor_id,
                                p.permission_name, p.grantor_principal_id, p.state"""
            rows = perms.execute_query(conn, sql, params)["rows"]
            return {
                "result": True,
                "scope": target.scope,
                "database": database,
                "visibility": "visible_only",
                "permissions": rows,
            }
    except Exception:
        return {"result": False, "error": "Could not inspect direct permissions"}


def info(
    principal,
    scope,
    instance_name="MSSQLSERVER",
    database=None,
    schema_name=None,
    object_name=None,
    object_type=None,
    endpoint=None,
):
    """
    Return direct permissions only, excluding inherited rights and column exceptions.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_permission.info Reports database database=ERP
    """
    try:
        target = perms.Target(
            scope, principal, database, schema_name, object_name, endpoint, object_type
        )
        with closing(connect(instance_name, __pillar__, 10, database or "master")) as conn:
            perms.check_visibility(conn, target)
            ids = perms.resolve(conn, target)
            current, columns = perms.snapshot(conn, target, ids)
            return {
                "result": True,
                "principal": principal,
                "scope": scope,
                "permissions": current,
                "column_exceptions": sorted({row[0] for row in columns}),
            }
    except Exception as exc:
        return {"result": False, "error": str(exc)}


def _check_identity(conn, target, ids):
    if perms.resolve(conn, target) != ids:
        raise RuntimeError("The SQL principal or securable changed during the operation")


def _apply(conn, target, ids, current, columns, changes):
    expected = current.copy()
    for name, change in changes.items():
        if change["new"] is None:
            expected.pop(name)
        else:
            expected[name] = change["new"]
    with closing(conn.cursor()) as cursor:
        for sql in perms.statements(target, changes):
            _check_identity(conn, target, ids)
            cursor.execute(sql)
            while cursor.nextset():
                pass
    _check_identity(conn, target, ids)
    if perms.snapshot(conn, target, ids) != (expected, columns):
        raise RuntimeError("Direct permission verification failed")


def manage(
    principal,
    scope,
    permissions=None,
    instance_name="MSSQLSERVER",
    database=None,
    schema_name=None,
    object_name=None,
    object_type=None,
    endpoint=None,
    exclude=None,
    exact=False,
    allow_revoke=False,
    allow_cascade=False,
    confirm=False,
    test=False,
):
    """
    Apply or preview permission groups for one principal and one securable.

    Supply lists keyed by grant, grant_with_grant, deny or revoke. The default
    leaves unlisted permissions untouched. Exact mode requires all three
    permission states and explicit permission to revoke unlisted entries.
    At database scope, omit unused groups outside exact mode. An empty list
    in permissions or exclude rejects the entire non-exact policy.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_permission.manage Reports database database=ERP \
            permissions='{"grant": ["SELECT"]}' test=True
    """
    try:
        if not isinstance(test, bool) or (not test and confirm is not True):
            raise ValueError("Use test=True to preview or confirm=True to apply")
        target = perms.Target(
            scope, principal, database, schema_name, object_name, endpoint, object_type
        )
        with closing(connect(instance_name, __pillar__, 15, database or "master")) as conn:
            if not test:
                conn.autocommit = False
            try:
                perms.check_visibility(conn, target)
                ids = perms.resolve(conn, target)
                current, columns = perms.snapshot(conn, target, ids)
                names = perms.available(conn, target, ids.kind)
                changes = perms.changes_for(
                    target,
                    current,
                    columns,
                    names,
                    permissions,
                    exclude,
                    exact,
                    allow_revoke,
                    allow_cascade,
                )
                if not changes:
                    return {"result": True, "changes": {}, "comment": "Direct permissions match"}
                perms.check_authority(conn, target, ids, changes)
                if test:
                    return {
                        "result": None,
                        "changes": changes,
                        "comment": "Would update direct permissions",
                    }
                _apply(conn, target, ids, current, columns, changes)
                conn.commit()
            except Exception:
                if not test:
                    conn.rollback()
                raise
            return {"result": True, "changes": changes, "comment": "Updated direct permissions"}
    except Exception as exc:
        return {"result": False, "changes": {}, "error": str(exc)}
