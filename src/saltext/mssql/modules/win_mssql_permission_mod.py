"""Inspect and manage explicit SQL Server permissions on the local Windows Minion."""

from contextlib import closing

from saltext.mssql.utils import _operation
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
    Return ``result`` and visible direct catalog ``items``, not effective rights.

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
            except (PermissionError, perms.VisibilityError):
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
                "items": [_catalog_item(row, database, instance_name) for row in rows],
            }
    except Exception:
        return {"result": False, "error": "Could not inspect direct permissions"}


def _catalog_item(row, database, instance_name):
    # Catalog entries include columns, grantors and classes outside manage's scope.
    identity = ("class", "major_id", "minor_id", "permission_name",
                "grantee_principal_id", "grantor_principal_id")
    observed = ("class_desc", "grantee_name", "grantor_name", "state", "state_desc")
    return {"id": {key: row[key] for key in identity},
            "scope": {"instance_name": instance_name, "database": database},
            "state": {key: row[key] for key in observed}, "settings": None}


def info(
    principal,
    scope,
    instance_name="MSSQLSERVER",
    database=None,
    schema_name=None,
    object_name=None,
    object_type=None,
    endpoint=None,
    include_settings=False,
):
    """
    Return direct permissions only, excluding inherited rights and column exceptions.
    Return exists and item. With include_settings, project non-exact settings (None
    for no manageable grants or denies) and unsupported entries in unmanaged.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_permission.info Reports database database=ERP
    """
    try:
        if type(include_settings) is not bool:
            raise perms.Refusal("include_settings must be a boolean")
        target = perms.Target(
            scope, principal, database, schema_name, object_name, endpoint, object_type
        )
        with closing(connect(instance_name, __pillar__, 10, database or "master")) as conn:
            perms.check_visibility(conn, target)
            ids = perms.resolve(conn, target)
            current, columns = perms.snapshot(conn, target, ids)
            identity = dict(vars(target), object_type=ids.kind)
            location = {"instance_name": instance_name}
            if identity.pop("database") is not None:
                location["database"] = database
            item = {
                "id": {key: value for key, value in identity.items() if value is not None},
                "scope": location,
                "settings": None,
                "state": {"permissions": current,
                          "column_exceptions": sorted({row[0] for row in columns})},
            }
            if include_settings:
                supported = set(perms.available(conn, target, ids.kind).values())
                groups, unmanaged = {}, {}
                for name, state in sorted(current.items()):
                    if name in supported:
                        groups.setdefault(state, []).append(name)
                    else:
                        unmanaged[name] = state
                item["settings"] = groups or None
                item["state"]["unmanaged"] = unmanaged
            return {"result": True, "exists": True, "item": item}
    except perms.Refusal as exc:
        return {"result": False, "error": str(exc)}
    except Exception:
        return {"result": False, "error": "Could not inspect direct permissions"}


def _check_identity(conn, target, ids):
    if perms.resolve(conn, target) != ids:
        raise perms.Refusal("The SQL principal or securable changed during the operation")


def _apply(conn, target, ids, current, changes):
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
    return expected


def manage(
    principal,
    scope,
    settings={},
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

    Return status, preview-only plan and confirmed changes.
    Supply lists keyed by grant, grant_with_grant, deny or revoke. The default
    leaves unlisted permissions untouched. Exact mode requires all three
    permission states and explicit permission to revoke unlisted entries.
    At every scope, omit unused groups outside exact mode. An empty list
    in settings or exclude rejects the entire non-exact policy.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_permission.manage Reports database database=ERP \
            settings='{"grant": ["SELECT"]}' test=True
    """
    status = "failed"
    changes = {}
    confirmed = {}
    phase = "validate"
    try:
        if type(test) is not bool or type(confirm) is not bool or (not test and not confirm):
            raise perms.Refusal("Use test=True to preview or confirm=True to apply")
        target = perms.Target(
            scope, principal, database, schema_name, object_name, endpoint, object_type
        )
        if not isinstance(settings, dict):
            raise perms.Refusal("Expected permission settings mapping")
        perms.validate_policy(target, None, settings, exclude, exact, allow_revoke, allow_cascade)
        phase = "read"
        with closing(connect(instance_name, __pillar__, 15, database or "master")) as conn:
            if not test:
                conn.autocommit = False
            try:
                perms.check_visibility(conn, target)
                ids = perms.resolve(conn, target)
                current, columns = perms.snapshot(conn, target, ids)
                names = perms.available(conn, target, ids.kind)
                phase = "plan"
                changes = perms.changes_for(
                    target,
                    current,
                    columns,
                    names,
                    settings,
                    exclude,
                    exact,
                    allow_revoke,
                    allow_cascade,
                )
                if not changes:
                    return _operation.outcome("noop", "Direct permissions match")
                perms.check_authority(conn, target, ids, changes)
                if test:
                    return _operation.outcome("planned", "Would update direct permissions", changes)
                status = "uncertain"
                phase = "write"
                expected = _apply(conn, target, ids, current, changes)
                phase = "readback"
                _check_identity(conn, target, ids)
                if perms.snapshot(conn, target, ids) != (expected, columns):
                    raise perms.Refusal("Direct permission verification failed")
            except Exception:
                if not test:
                    conn.rollback()
                status = "failed"
                raise
            # A failed commit acknowledgement is not proof of rollback.
            phase = "commit"
            conn.commit()
            confirmed = changes
            phase = "cleanup"
            return _operation.outcome("applied", "Updated direct permissions", confirmed)
    except Exception as exc:
        if confirmed:
            status = "partial"
        error = str(exc) if isinstance(exc, perms.Refusal) else "Permission operation failed"
        if status == "uncertain":
            error += "; outcome uncertain, inspect before retrying"
        code = {"validate": "invalid_argument", "read": "read_failed", "plan": "planning_failed",
                "readback": "verification_failed", "cleanup": "cleanup_failed"}.get(phase)
        if isinstance(exc, perms.VisibilityError):
            code = "permission_denied"
        return _operation.outcome(status, error, confirmed, stage=phase,
                                  code=None if status == "uncertain" else code)
