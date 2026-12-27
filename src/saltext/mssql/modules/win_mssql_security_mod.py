"""Local SQL Server logins, database users, roles, and memberships."""
from __future__ import annotations

from saltext.mssql.utils import _security
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils import _connection
from saltext.mssql.utils._platform import is_windows
from saltext.mssql.utils._sql import execute_query
from saltext.mssql.utils._sql import quote_identifier


__virtualname__ = "win_mssql_security"


def __virtual__():
    if not is_windows():
        return False, "win_mssql_security is supported only on Windows Minions"
    return __virtualname__


def _query(sql, params=(), instance_name="MSSQLSERVER", database="master"):
    conn = connect(instance_name, __pillar__, 5, database)
    try:
        result = execute_query(conn, sql, params)
        columns = result["columns"]
        if not columns or len(set(columns)) != len(columns):
            raise _security.Refusal("Missing or ambiguous principal catalog columns")
        return result
    finally:
        conn.close()


def _run(sql, instance_name="MSSQLSERVER", confirm=False, database="master"):
    if confirm is not True:
        return {"result": False, "error": "A modifying security operation requires confirm=True"}
    conn = connect(instance_name, __pillar__, 15, database)
    try:
        cursor = conn.cursor()
        try:
            cursor.execute(sql)
            count = int(cursor.rowcount)
            while cursor.nextset():
                pass
            return {"result": True, "rowcount": count}
        finally:
            cursor.close()
    finally:
        conn.close()


_ALL = object()


def _principal_sql(kind, scope, named, expand):
    """Use only fixed fragments; keep legacy list filters separate from name lookup."""
    if kind == "login":
        alias = "sp"
        fields = """sp.name, sp.type_desc AS login_type, sp.is_disabled,
                    sp.default_database_name, sp.create_date, sp.modify_date,
                    sl.is_policy_checked, sl.is_expiration_checked"""
        source = """sys.server_principals AS sp
            LEFT JOIN sys.sql_logins AS sl ON sp.principal_id = sl.principal_id"""
        where = "sp.name = ?" if named else "sp.type IN ('S', 'U', 'G') AND sp.name NOT LIKE '##%'"
    elif kind == "user":
        alias = "dp"
        fields = """dp.name, dp.type_desc AS user_type, dp.default_schema_name,
                    sp.name AS login_name, dp.create_date, dp.modify_date"""
        source = """sys.database_principals AS dp
            LEFT JOIN sys.server_principals AS sp ON dp.sid = sp.sid"""
        where = "dp.name = ?" if named else (
            "dp.type IN ('S', 'U', 'G', 'E', 'X') "
            "AND dp.name NOT IN ('dbo','guest','sys','INFORMATION_SCHEMA')"
        )
    else:
        alias = "rp" if expand else ""
        prefix = "rp." if expand else ""
        fields = prefix + "name, "
        if scope == "database":
            fields += prefix + "type_desc, "
        fields += f"{prefix}is_fixed_role, {prefix}create_date, {prefix}modify_date"
        source = f"sys.{scope}_principals" + (" AS rp" if expand else "")
        where = prefix + "type = 'R'" + (f" AND {prefix}name = ?" if named else "")

    order = f"{alias}.name" if alias else "name"
    if expand:
        root, target = ("role", "member") if kind == "role" else ("member", "role")
        fields += ", related.name AS related_name"
        source += f"""
            LEFT JOIN sys.{scope}_role_members AS edge
              ON edge.{root}_principal_id = {alias}.principal_id
            LEFT JOIN sys.{scope}_principals AS related
              ON related.principal_id = edge.{target}_principal_id"""
        order += ", related.name"
    return f"SELECT {fields} FROM {source} WHERE {where} ORDER BY {order}"


def _inventory(kind, scope, instance_name, expand, database="master", name=_ALL):
    detail = "members" if kind == "role" else "roles"
    if not isinstance(expand, bool):
        return {"result": False, "error": f"include_{detail} must be a boolean"}
    named = name is not _ALL
    if named and (not isinstance(name, str) or not name or "\x00" in name):
        return {"result": False, "error": "Invalid principal name"}
    try:
        sql = _principal_sql(kind, scope, named, expand)
        rows = _query(sql, (name,) if named else (), instance_name, database)["rows"]
        if expand:
            grouped = {}
            for row in rows:
                related = row.pop("related_name")
                principal = grouped.setdefault(row["name"], row)
                names = principal.setdefault(detail, [])
                if related is not None:
                    names.append(related)
            rows = list(grouped.values())
        if named:
            return {"result": True, "exists": bool(rows), kind: rows[0] if rows else None}
        result = {"result": True, kind + "s": rows}
        if scope == "database":
            result["database"] = database
        return result
    except Exception as exc:
        # Preserve only the two public denial diagnostics, never driver text.
        for denial in ("catalog denied", "access denied"):
            if exc.args == (denial,):
                return {"result": False, "error": denial}
        return {"result": False, "error": "Unable to read principal catalog"}


def login_list(instance_name="MSSQLSERVER", include_roles=False):
    """List visible server logins in ``logins``.

    ``include_roles`` adds only visible direct roles by name.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_security.login_list include_roles=True
    """
    return _inventory("login", "server", instance_name, include_roles)


def login_info(name, instance_name="MSSQLSERVER", include_roles=False):
    """Return ``exists`` and ``login`` (None if not visible).

    ``include_roles`` adds only visible direct roles by name.
    Legacy name matching does not check principal type.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_security.login_info name=app include_roles=True
    """
    return _inventory("login", "server", instance_name, include_roles, name=name)


def _login_password(name, password_profile):
    profile = name if password_profile is None else password_profile
    password = (_connection.pillar_root(__pillar__).get("security", {}).get("sql_logins", {})
                .get(profile, {}).get("password"))
    try:
        return _connection.resolved_credential(password)
    except _connection.InvalidProfile:
        raise _security.Refusal("Creating a SQL login requires a protected Pillar password") from None


def _direct_plan(instance_name, name, kind, expected, database=None, **options):
    """Never turn a confirmed one-shot request into a different operation."""
    def query(sql, params=(), db="master"):
        return _query(sql, params, instance_name, db)["rows"]

    try:
        todo = _security.plan(query, name, kind, database, options, {})
    except _security.Refusal:
        raise
    except Exception:
        raise _security.Refusal("Unable to verify principal metadata") from None
    if not todo and expected in ("enabled", "updated"):
        return None
    if len(todo) != 1 or todo[0][0] != expected:
        raise _security.Refusal("Principal state does not permit the requested operation")
    return todo[0][2]


def _direct_change(instance_name, name, kind, expected, database=None, **options):
    sql = _direct_plan(instance_name, name, kind, expected, database, **options)
    if sql is None:
        return {"result": True, "rowcount": 0}
    result = _run(sql, instance_name, confirm=True, database=database or "master")
    if database is not None:
        result.pop("rowcount", None)
    return result


def _membership(instance_name, role, kind, member, add, database=None):
    if type(add) is not bool:
        raise ValueError("add must be a boolean")
    _security.ident(member)
    key = "add" if add else "drop"
    options = {"members": [member]} if add else {"remove_members": [member], "allow_remove": True}
    result = _direct_change(instance_name, role, kind, f"{key}:{member}", database,
                            membership_only=True, **options)
    return {"role": role, "member": member, "added": add, **result}


def create_login(name, login_type="windows", password_profile=None, instance_name="MSSQLSERVER",
                 default_database="master", check_policy=True, check_expiration=False, confirm=False):
    """Create a Windows or SQL login. SQL passwords are read only from Pillar."""
    if confirm is not True:
        return {"result": False, "error": "Creating a login requires confirm=True"}
    try:
        login_id = _security.ident(name)
        _security.ident(default_database)
        login_type = str(login_type).lower()
        if login_type == "windows":
            sql = f"CREATE LOGIN {login_id} FROM WINDOWS WITH DEFAULT_DATABASE = {quote_identifier(default_database)}"
        elif login_type == "sql":
            if type(check_expiration) is not bool or type(check_policy) is not bool:
                raise ValueError("SQL login policy flags must be booleans")
            if check_expiration and not check_policy:
                raise ValueError("check_expiration=True requires check_policy=True")
            password = _login_password(name, password_profile)
            escaped = str(password).replace("'", "''")
            policy = "ON" if check_policy else "OFF"
            expiration = "ON" if check_expiration else "OFF"
            sql = (
                f"CREATE LOGIN {login_id} WITH PASSWORD = N'{escaped}', "
                f"CHECK_POLICY = {policy}, CHECK_EXPIRATION = {expiration}, "
                f"DEFAULT_DATABASE = {quote_identifier(default_database)}"
            )
        else:
            raise ValueError("login_type must be 'windows' or 'sql'")
        _direct_plan(instance_name, name, "login", "created", login_type=login_type,
                     default_database=default_database)
        result = _run(sql, instance_name, confirm=True)
        return {"result": True, "name": name, "login_type": login_type, **result}
    except Exception:
        # ODBC exceptions may contain the entire CREATE statement.
        return {"result": False, "error": "Login creation failed; check profile, policy and authority"}


def set_login_enabled(name, enabled=True, instance_name="MSSQLSERVER", confirm=False):
    """Enable or disable an existing SQL Server login."""
    if confirm is not True:
        return {"result": False, "error": "Changing login state requires confirm=True"}
    try:
        if type(enabled) is not bool:
            raise ValueError("enabled must be a boolean")
        result = _direct_change(instance_name, name, "login", "enabled", enabled=enabled)
        return {"name": name, "enabled": enabled, **result}
    except Exception as exc:
        return {"result": False, "error": str(exc)}


def drop_login(name, instance_name="MSSQLSERVER", confirm=False):
    """Drop a SQL Server login with explicit confirmation."""
    if confirm is not True:
        return {"result": False, "error": "Dropping a login requires confirm=True"}
    try:
        result = _direct_change(instance_name, name, "login", "removed", absent=True, allow_drop=True)
        return {"name": name, **result}
    except Exception as exc:
        return {"result": False, "error": str(exc)}


def database_users(database, instance_name="MSSQLSERVER", include_roles=False):
    """List visible database users in ``users``.

    ``include_roles`` adds only visible direct roles by name.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_security.database_users database=Sales include_roles=True
    """
    return _inventory("user", "database", instance_name, include_roles, database)


def database_user_info(name, database, instance_name="MSSQLSERVER", include_roles=False):
    """Return ``exists`` and ``user`` (None if not visible).

    ``include_roles`` adds only visible direct roles by name.
    Legacy name matching does not check principal type.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_security.database_user_info name=reader database=Sales include_roles=True
    """
    return _inventory("user", "database", instance_name, include_roles, database, name=name)


def create_database_user(name, database, login_name=None, default_schema=None,
                         instance_name="MSSQLSERVER", confirm=False):
    """Create a database user mapped to a login or WITHOUT LOGIN."""
    if confirm is not True:
        return {"result": False, "error": "Creating a database user requires confirm=True"}
    try:
        result = _direct_change(instance_name, name, "user", "created", database,
                                login_name=login_name, default_schema=default_schema)
        return {"database": database, "name": name, **result}
    except Exception as exc:
        return {"result": False, "error": str(exc)}


def drop_database_user(name, database, instance_name="MSSQLSERVER", confirm=False):
    """Drop a database user with explicit confirmation."""
    if confirm is not True:
        return {"result": False, "error": "Dropping a database user requires confirm=True"}
    try:
        result = _direct_change(instance_name, name, "user", "removed", database,
                                absent=True, allow_drop=True)
        return {"database": database, "name": name, **result}
    except Exception as exc:
        return {"result": False, "error": str(exc)}


def database_role_membership(role, member, database, instance_name="MSSQLSERVER"):
    """Check whether a database user belongs to a database role."""
    try:
        rows = _query("""
            SELECT 1 AS is_member
            FROM sys.database_role_members AS drm
            JOIN sys.database_principals AS r ON drm.role_principal_id = r.principal_id
            JOIN sys.database_principals AS m ON drm.member_principal_id = m.principal_id
            WHERE r.name = ? AND m.name = ?
        """, (role, member), instance_name, database)["rows"]
        return {"result": True, "is_member": bool(rows), "role": role, "member": member, "database": database}
    except Exception as exc:
        return {"result": False, "error": str(exc)}


def set_database_role_member(role, member, database, add=True, instance_name="MSSQLSERVER", confirm=False):
    """Add or remove a database user from a database role."""
    if confirm is not True:
        return {"result": False, "error": "Changing role membership requires confirm=True"}
    try:
        result = _membership(instance_name, role, "database_role", member, add, database)
        return {"database": database, **result}
    except Exception as exc:
        return {"result": False, "error": str(exc)}


def server_role_list(instance_name="MSSQLSERVER", include_members=False):
    """List visible server roles in ``roles``.

    ``include_members`` adds only visible direct members by name.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_security.server_role_list include_members=True
    """
    return _inventory("role", "server", instance_name, include_members)


def server_role_info(name, instance_name="MSSQLSERVER", include_members=False):
    """Return ``exists`` and ``role`` (None if not visible).

    ``include_members`` adds only visible direct members by name.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_security.server_role_info name=operators include_members=True
    """
    return _inventory("role", "server", instance_name, include_members, name=name)


def server_role_membership(role, member, instance_name="MSSQLSERVER"):
    """Check server-role membership."""
    try:
        rows = _query("""
            SELECT 1 AS is_member
            FROM sys.server_role_members AS rm
            JOIN sys.server_principals AS r ON rm.role_principal_id = r.principal_id
            JOIN sys.server_principals AS m ON rm.member_principal_id = m.principal_id
            WHERE r.name = ? AND m.name = ?
        """, (role, member), instance_name)["rows"]
        return {"result": True, "is_member": bool(rows), "role": role, "member": member}
    except Exception as exc:
        return {"result": False, "error": str(exc)}


def set_server_role_member(role, member, add=True, instance_name="MSSQLSERVER", confirm=False):
    """Add or remove a login from a server role."""
    if confirm is not True:
        return {"result": False, "error": "Changing server-role membership requires confirm=True"}
    try:
        return _membership(instance_name, role, "server_role", member, add)
    except Exception as exc:
        return {"result": False, "error": str(exc)}


def database_role_list(database, instance_name="MSSQLSERVER", include_members=False):
    """List visible database roles in ``roles``.

    ``include_members`` adds only visible direct members by name.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_security.database_role_list database=Sales include_members=True
    """
    return _inventory("role", "database", instance_name, include_members, database)


def database_role_info(name, database, instance_name="MSSQLSERVER", include_members=False):
    """Return ``exists`` and ``role`` (None if not visible).

    ``include_members`` adds only visible direct members by name.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_security.database_role_info name=db_owner database=Sales include_members=True
    """
    return _inventory("role", "database", instance_name, include_members, database, name=name)


def create_database_role(name, database, owner=None, instance_name="MSSQLSERVER", confirm=False):
    """Create a user-defined database role."""
    if confirm is not True:
        return {"result": False, "error": "Creating a database role requires confirm=True"}
    try:
        result = _direct_change(instance_name, name, "database_role", "created", database,
                                owner=owner)
        return {"database": database, "role": name, **result}
    except Exception as exc:
        return {"result": False, "error": str(exc)}


def drop_database_role(name, database, instance_name="MSSQLSERVER", confirm=False):
    """Drop a database role with explicit confirmation."""
    if confirm is not True:
        return {"result": False, "error": "Dropping a database role requires confirm=True"}
    try:
        result = _direct_change(instance_name, name, "database_role", "removed", database,
                                absent=True, allow_drop=True)
        return {"database": database, "role": name, **result}
    except Exception as exc:
        return {"result": False, "error": str(exc)}


def map_database_user(name, login_name, database, instance_name="MSSQLSERVER", confirm=False):
    """Remap an existing database user to a server login."""
    if confirm is not True:
        return {"result": False, "error": "Remapping a database user requires confirm=True"}
    try:
        _security.ident(login_name)
        result = _direct_change(instance_name, name, "user", "updated", database,
                                login_name=login_name, allow_remap=True)
        return {"database": database, "user": name, "login": login_name, **result}
    except Exception as exc:
        return {"result": False, "error": str(exc)}


def create_server_role(name, owner=None, instance_name="MSSQLSERVER", confirm=False):
    """Create a user-defined server role."""
    if confirm is not True:
        return {"result": False, "error": "Creating a server role requires confirm=True"}
    try:
        result = _direct_change(instance_name, name, "server_role", "created",
                                owner=owner)
        return {"role": name, **result}
    except Exception as exc:
        return {"result": False, "error": str(exc)}


def drop_server_role(name, instance_name="MSSQLSERVER", confirm=False):
    """Drop a user-defined server role with explicit confirmation."""
    if confirm is not True:
        return {"result": False, "error": "Dropping a server role requires confirm=True"}
    try:
        result = _direct_change(instance_name, name, "server_role", "removed",
                                absent=True, allow_drop=True)
        return {"role": name, **result}
    except Exception as exc:
        return {"result": False, "error": str(exc)}


def manage_principal(name, kind, database=None, options=None, instance_name="MSSQLSERVER",
                     test=True, confirm=False):
    """Return result and verified changes or a read-only plan (default).

    Use a principal state for normal operation. Writes require test=False and
    confirm=True. Only a protected Pillar profile can supply a CREATE password.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_security.manage_principal name=app kind=login test=True
    """
    changes = {}

    def query(sql, params=(), db="master"):
        return _query(sql, params, instance_name, db)["rows"]

    try:
        if type(test) is not bool or (not test and confirm is not True):
            raise _security.Refusal("Writes require test=False and confirm=True")
        options = {} if options is None else options
        identities = {}
        todo = _security.plan(query, name, kind, database, options, identities)
        if todo and todo[0][2] is None and todo[0][1]["login_type"] == "sql":
            _login_password(name, options.get("password_profile"))
        if test:
            return {"result": True, "changes": {key: diff for key, diff, _ in todo}}
        # Check again after planning (including password preflight). Each
        # subsequent write follows the previous step's full readback.
        if todo and _security.plan(query, name, kind, database, options, identities) != todo:
            raise _security.Refusal("Principal plan changed before execution")
        for index, (key, diff, sql) in enumerate(todo):
            if sql is None:
                result = create_login(**diff, password_profile=options.get("password_profile"),
                                      instance_name=instance_name, confirm=True)
            else:
                result = _run(sql, instance_name, confirm=True, database=database or "master")
            if result.get("result") is not True:
                raise _security.Refusal(f"Principal operation {key} failed; check SQL permissions and profile")
            verify = options
            if sql is None:
                # Presence-only does not constrain an existing login, but CREATE
                # must have produced the expected authentication type and defaults.
                verify = {"login_type": diff["login_type"], "default_database": diff["default_database"]}
                if diff["login_type"] == "sql":
                    verify.update(check_policy=diff["check_policy"], check_expiration=diff["check_expiration"])
            if key == "removed":
                identities.pop((database, name))
            elif kind == "user" and key == "updated" and "login" in diff:
                # ALTER USER WITH LOGIN changes only the SID of the pinned identity.
                target = identities[None, diff["login"]["new"]]
                identities[database, name] = identities[database, name]._replace(sid=target.sid)
            remaining = _security.plan(query, name, kind, database, verify, identities,
                                       created=key == "created")
            if remaining != todo[index + 1:]:
                raise _security.Refusal(f"Readback mismatch after {key}; inspect principal before retry")
            changes[key] = diff
        return {"result": True, "changes": changes}
    except _security.Refusal as exc:
        return {"result": False, "changes": changes, "error": str(exc)}
    except Exception:
        return {"result": False, "changes": changes,
                "error": "Principal query or change failed; inspect SQL metadata and authority"}
