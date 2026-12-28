"""Local SQL Server logins, database users, roles, and memberships."""
from __future__ import annotations

from saltext.mssql.utils import _operation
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
        return _rejected("A modifying security operation requires confirm=True")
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


def _principal_sql(kind, scope, named, expand, settings):
    """Use the list predicate to distinguish excluded principals from absence."""
    if kind == "login":
        alias = "sp"
        fields = """sp.name, sp.type_desc AS login_type, sp.is_disabled,
                    sp.default_database_name, sp.create_date, sp.modify_date,
                    sl.is_policy_checked, sl.is_expiration_checked"""
        source = """sys.server_principals AS sp
            LEFT JOIN sys.sql_logins AS sl ON sp.principal_id = sl.principal_id"""
        where = "sp.type IN ('S', 'U', 'G') AND sp.name NOT LIKE '##%'"
    elif kind == "user":
        alias = "dp"
        fields = """dp.name, dp.type_desc AS user_type, dp.default_schema_name,
                    sp.name AS login_name, dp.create_date, dp.modify_date"""
        source = """sys.database_principals AS dp
            LEFT JOIN sys.server_principals AS sp ON dp.sid = sp.sid"""
        where = (
            "dp.type IN ('S', 'U', 'G', 'E', 'X') "
            "AND dp.name NOT IN ('dbo','guest','sys','INFORMATION_SCHEMA')"
        )
        if settings:
            fields += ", dp.authentication_type, sp.type AS mapped_type"
            source += " AND sp.type IN ('S','U','G')"
    else:
        alias = "rp" if expand or settings or named else ""
        prefix = "rp." if alias else ""
        fields = prefix + "name, "
        if scope == "database":
            fields += prefix + "type_desc, "
        fields += f"{prefix}is_fixed_role, {prefix}create_date, {prefix}modify_date"
        source = f"sys.{scope}_principals" + (" AS rp" if alias else "")
        where = prefix + "type = 'R'"
        if settings:
            fields += ", own.name AS owner"
            source += (f" LEFT JOIN sys.{scope}_principals AS own"
                       " ON rp.owning_principal_id = own.principal_id")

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
    if named:
        # A sentinel preserves visibility even on zero matches, in one query.
        visibility = ("HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW ANY DEFINITION')" if scope == "server"
                      else "HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'VIEW DEFINITION')")
        ordering = " ORDER BY item.related_name" if expand else ""
        return f"""SELECT item.*, {visibility} AS catalog_visible
                   FROM (SELECT 1 AS anchor) AS guard_row
                   LEFT JOIN (SELECT {fields}, CASE WHEN {where} THEN 1 ELSE 0 END AS supported
                              FROM {source} WHERE {alias}.name = ?) AS item ON 1=1{ordering}"""
    return f"SELECT {fields} FROM {source} WHERE {where} ORDER BY {order}"


def _inventory(kind, scope, instance_name, expand, database="master", name=_ALL, include_settings=False):
    detail = "members" if kind == "role" else "roles"
    if not isinstance(expand, bool):
        return {"result": False, "error": f"include_{detail} must be a boolean"}
    if type(include_settings) is not bool:
        return {"result": False, "error": "include_settings must be a boolean"}
    named = name is not _ALL
    if named and (not isinstance(name, str) or not name or "\x00" in name):
        return {"result": False, "error": "Invalid principal name"}
    try:
        if scope == "database":
            _security.ident(database)
        if named:
            _security.ident(name)
        sql = _principal_sql(kind, scope, named, expand, include_settings)
        rows = [dict(row) for row in _query(sql, (name,) if named else (), instance_name, database)["rows"]]
        if named:
            if not rows or any(row.pop("catalog_visible") != 1 for row in rows):
                return {"result": False, "error": "Insufficient principal catalog visibility"}
            if len(rows) == 1 and rows[0]["name"] is None:
                rows = []
            if any(row.pop("supported") != 1 or row["name"] != name for row in rows):
                return {"result": False, "error": "Principal type, name or inventory scope mismatch"}
        if expand:
            grouped = {}
            for row in rows:
                related = row.pop("related_name")
                if row["name"] in grouped:
                    principal = grouped[row["name"]]
                    if row != {k: v for k, v in principal.items() if k != detail}:
                        raise _security.Refusal("Ambiguous principal")
                else:
                    principal = grouped[row["name"]] = row
                names = principal.setdefault(detail, [])
                if related is not None:
                    names.append(related)
            rows = list(grouped.values())
        if len({row["name"] for row in rows}) != len(rows):
            raise _security.Refusal("Ambiguous principal")
        location = {"instance_name": instance_name}
        if scope == "database":
            location["database"] = database
        items = []
        for row in rows:
            projection = _security.settings(kind, row) if include_settings else None
            item = {"id": {"name": row.pop("name")}, "scope": location.copy(),
                    "settings": projection, "state": row}
            if expand:
                item["relationships"] = {detail: row.pop(detail)}
            items.append(item)
        if named:
            return {"result": True, "exists": bool(items), "item": items[0] if items else None}
        return {"result": True, "items": items, "visibility": "visible_only"}
    except Exception as exc:
        # Preserve only the two public denial diagnostics, never driver text.
        for denial in ("catalog denied", "access denied"):
            if exc.args == (denial,):
                return {"result": False, "error": denial}
        return {"result": False, "error": "Unable to read principal catalog"}


def login_list(instance_name="MSSQLSERVER", include_roles=False, include_settings=False):
    """List visible server logins in ``items``.

    ``include_roles`` adds only visible direct roles by name.
    ``include_settings=True`` adds present options or None for incomplete metadata.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_security.login_list include_roles=True
    """
    return _inventory("login", "server", instance_name, include_roles,
                      include_settings=include_settings)


def login_info(name, instance_name="MSSQLSERVER", include_roles=False, include_settings=False):
    """Return ``exists`` and ``item`` (None if absent with visibility).

    ``include_roles`` adds only visible direct roles by name.
    ``include_settings=True`` adds present options or None for incomplete metadata.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_security.login_info name=app include_roles=True
    """
    return _inventory("login", "server", instance_name, include_roles, name=name,
                      include_settings=include_settings)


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


def _rejected(error):
    return _operation.outcome("failed", error, stage="plan", code="preflight_failed",
                              attempted=False, verified=False)


def _attempt(sql, instance_name, database=None):
    """One-shot submission only: rowcount is not readback."""
    try:
        result = _run(sql, instance_name, confirm=True, database=database or "master")
    except Exception:
        return _operation.outcome("uncertain", "Principal operation not verified; inspect before retrying",
                                  attempted=True, verified=False)
    if database is not None:
        result.pop("rowcount", None)
    metadata = {"rowcount": result["rowcount"]} if "rowcount" in result else {}
    return _operation.outcome("accepted", "Principal operation submitted without readback",
                              attempted=True, verified=False, **metadata)


def _direct_change(instance_name, name, kind, expected, database=None, **options):
    sql = _direct_plan(instance_name, name, kind, expected, database, **options)
    if sql is None:
        return _operation.outcome("noop", "Principal already matches", attempted=False, verified=True)
    return _attempt(sql, instance_name, database)


def _membership(instance_name, role, kind, member, add, database=None):
    if type(add) is not bool:
        raise _security.Refusal("add must be a boolean")
    _security.ident(member)
    key = "add" if add else "drop"
    options = {"members": [member]} if add else {"remove_members": [member], "allow_remove": True}
    result = _direct_change(instance_name, role, kind, f"{key}:{member}", database,
                            membership_only=True, **options)
    return {"name": role, "role": role, "member": member, "added": add, **result}


def create_login(name, settings={}, password_profile=None, instance_name="MSSQLSERVER", confirm=False):
    """Submit CREATE immediately with confirm=True. Accepted is not verified.

    Use login_type, default_database, check_policy and check_expiration in
    settings. SQL passwords are read only from Pillar. No preview; this
    example deliberately omits confirmation and will refuse to write.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_security.create_login name=app settings='{"login_type":"sql"}' confirm=False
    """
    if confirm is not True:
        return _rejected("Creating a login requires confirm=True")
    try:
        options = _security.requested("login", settings, "present", password_profile, False, False, False, False)
        login_type = options.get("login_type", "windows").lower()
        default_database = options.get("default_database", "master")
        check_policy = options.get("check_policy", True)
        check_expiration = options.get("check_expiration", False)
        login_id = _security.ident(name)
        _security.ident(default_database)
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
        result = _attempt(sql, instance_name)
        return {"name": name, "login_type": login_type, **result}
    except Exception:
        # ODBC exceptions may contain the entire CREATE statement.
        return _rejected("Login creation failed; check profile, policy and authority")


def set_login_enabled(name, enabled=True, instance_name="MSSQLSERVER", confirm=False):
    """Enable or disable an existing SQL Server login."""
    if confirm is not True:
        return _rejected("Changing login state requires confirm=True")
    try:
        if type(enabled) is not bool:
            raise _security.Refusal("enabled must be a boolean")
        result = _direct_change(instance_name, name, "login", "enabled", enabled=enabled)
        return {"name": name, "enabled": enabled, **result}
    except _security.Refusal as exc:
        return _rejected(str(exc))
    except Exception:
        return _rejected("Unable to validate principal operation")


def drop_login(name, instance_name="MSSQLSERVER", confirm=False):
    """Drop a SQL Server login with explicit confirmation."""
    if confirm is not True:
        return _rejected("Dropping a login requires confirm=True")
    try:
        result = _direct_change(instance_name, name, "login", "removed", absent=True, allow_drop=True)
        return {"name": name, **result}
    except _security.Refusal as exc:
        return _rejected(str(exc))
    except Exception:
        return _rejected("Unable to validate principal operation")


def database_users(database, instance_name="MSSQLSERVER", include_roles=False, include_settings=False):
    """List visible database users in ``items``.

    ``include_roles`` adds only visible direct roles by name.
    ``include_settings=True`` adds present options or None for incomplete metadata.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_security.database_users database=Sales include_roles=True
    """
    return _inventory("user", "database", instance_name, include_roles, database,
                      include_settings=include_settings)


def database_user_info(name, database, instance_name="MSSQLSERVER", include_roles=False, include_settings=False):
    """Return ``exists`` and ``item`` (None if absent with visibility).

    ``include_roles`` adds only visible direct roles by name.
    ``include_settings=True`` adds present options or None for incomplete metadata.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_security.database_user_info name=reader database=Sales include_roles=True
    """
    return _inventory("user", "database", instance_name, include_roles, database, name=name,
                      include_settings=include_settings)


def create_database_user(name, database, login_name=None, default_schema=None,
                         instance_name="MSSQLSERVER", confirm=False):
    """Create a database user mapped to a login or WITHOUT LOGIN."""
    if confirm is not True:
        return _rejected("Creating a database user requires confirm=True")
    try:
        result = _direct_change(instance_name, name, "user", "created", database,
                                login_name=login_name, default_schema=default_schema)
        return {"database": database, "name": name, **result}
    except _security.Refusal as exc:
        return _rejected(str(exc))
    except Exception:
        return _rejected("Unable to validate principal operation")


def drop_database_user(name, database, instance_name="MSSQLSERVER", confirm=False):
    """Drop a database user with explicit confirmation."""
    if confirm is not True:
        return _rejected("Dropping a database user requires confirm=True")
    try:
        result = _direct_change(instance_name, name, "user", "removed", database,
                                absent=True, allow_drop=True)
        return {"database": database, "name": name, **result}
    except _security.Refusal as exc:
        return _rejected(str(exc))
    except Exception:
        return _rejected("Unable to validate principal operation")


def _probe_membership(role, member, instance_name, database):
    def query(sql, params=(), db="master"):
        return _query(sql, params, instance_name, db)["rows"]

    try:
        _security.ident(role)
        _security.ident(member)
        if database is not None:
            _security.ident(database)
        identities = {}
        _security.inspect_scope(query, database, identities)
        parent = _security.lookup(query, role, database, identities)
        target = _security.lookup(query, member, database, identities)
        if (not parent or parent["type"] != "R" or not target
                or target["type"] not in ("S", "G", "U", "R") or member == role):
            raise _security.Refusal("Missing or incompatible membership principal")
        members = _security.direct_members(query, parent, database)
        present = member in members
        if (present and members[member] != target["principal_id"]) or (
                not present and target["principal_id"] in members.values()):
            raise _security.Refusal("Inconsistent membership identity")
        return {"result": True, "is_member": present, "role": role, "member": member}
    except _security.Refusal as exc:
        return {"result": False, "error": str(exc)}
    except Exception:
        return {"result": False, "error": "Unable to verify role membership"}


def database_role_membership(role, member, database, instance_name="MSSQLSERVER"):
    """Check direct membership; require visible role and member in this database."""
    if database is None:
        return {"result": False, "error": "A database is required"}
    return {"database": database, **_probe_membership(role, member, instance_name, database)}


def set_database_role_member(role, member, database, add=True, instance_name="MSSQLSERVER", confirm=False):
    """Add or remove a database user from a database role."""
    if confirm is not True:
        return _rejected("Changing role membership requires confirm=True")
    try:
        result = _membership(instance_name, role, "database_role", member, add, database)
        return {"database": database, **result}
    except _security.Refusal as exc:
        return _rejected(str(exc))
    except Exception:
        return _rejected("Unable to validate principal operation")


def server_role_list(instance_name="MSSQLSERVER", include_members=False, include_settings=False):
    """List visible server roles in ``items``.

    ``include_members`` adds only visible direct members by name.
    ``include_settings=True`` adds present options or None for incomplete metadata.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_security.server_role_list include_members=True
    """
    return _inventory("role", "server", instance_name, include_members,
                      include_settings=include_settings)


def server_role_info(name, instance_name="MSSQLSERVER", include_members=False, include_settings=False):
    """Return ``exists`` and ``item`` (None if absent with visibility).

    ``include_members`` adds only visible direct members by name.
    ``include_settings=True`` adds present options or None for incomplete metadata.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_security.server_role_info name=operators include_members=True
    """
    return _inventory("role", "server", instance_name, include_members, name=name,
                      include_settings=include_settings)


def server_role_membership(role, member, instance_name="MSSQLSERVER"):
    """Check direct membership; require visible role and member on this server."""
    return _probe_membership(role, member, instance_name, None)


def set_server_role_member(role, member, add=True, instance_name="MSSQLSERVER", confirm=False):
    """Add or remove a login from a server role."""
    if confirm is not True:
        return _rejected("Changing server-role membership requires confirm=True")
    try:
        return _membership(instance_name, role, "server_role", member, add)
    except _security.Refusal as exc:
        return _rejected(str(exc))
    except Exception:
        return _rejected("Unable to validate principal operation")


def database_role_list(database, instance_name="MSSQLSERVER", include_members=False, include_settings=False):
    """List visible database roles in ``items``.

    ``include_members`` adds only visible direct members by name.
    ``include_settings=True`` adds present options or None for incomplete metadata.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_security.database_role_list database=Sales include_members=True
    """
    return _inventory("role", "database", instance_name, include_members, database,
                      include_settings=include_settings)


def database_role_info(name, database, instance_name="MSSQLSERVER", include_members=False, include_settings=False):
    """Return ``exists`` and ``item`` (None if absent with visibility).

    ``include_members`` adds only visible direct members by name.
    ``include_settings=True`` adds present options or None for incomplete metadata.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_security.database_role_info name=db_owner database=Sales include_members=True
    """
    return _inventory("role", "database", instance_name, include_members, database, name=name,
                      include_settings=include_settings)


def create_database_role(name, database, owner=None, instance_name="MSSQLSERVER", confirm=False):
    """Create a user-defined database role."""
    if confirm is not True:
        return _rejected("Creating a database role requires confirm=True")
    try:
        result = _direct_change(instance_name, name, "database_role", "created", database,
                                owner=owner)
        return {"database": database, "role": name, "name": name, **result}
    except _security.Refusal as exc:
        return _rejected(str(exc))
    except Exception:
        return _rejected("Unable to validate principal operation")


def drop_database_role(name, database, instance_name="MSSQLSERVER", confirm=False):
    """Drop a database role with explicit confirmation."""
    if confirm is not True:
        return _rejected("Dropping a database role requires confirm=True")
    try:
        result = _direct_change(instance_name, name, "database_role", "removed", database,
                                absent=True, allow_drop=True)
        return {"database": database, "role": name, "name": name, **result}
    except _security.Refusal as exc:
        return _rejected(str(exc))
    except Exception:
        return _rejected("Unable to validate principal operation")


def map_database_user(name, login_name, database, instance_name="MSSQLSERVER", confirm=False):
    """Remap an existing database user to a server login."""
    if confirm is not True:
        return _rejected("Remapping a database user requires confirm=True")
    try:
        _security.ident(login_name)
        result = _direct_change(instance_name, name, "user", "updated", database,
                                login_name=login_name, allow_remap=True)
        return {"database": database, "name": name, "user": name, "login": login_name, **result}
    except _security.Refusal as exc:
        return _rejected(str(exc))
    except Exception:
        return _rejected("Unable to validate principal operation")


def create_server_role(name, owner=None, instance_name="MSSQLSERVER", confirm=False):
    """Create a user-defined server role."""
    if confirm is not True:
        return _rejected("Creating a server role requires confirm=True")
    try:
        result = _direct_change(instance_name, name, "server_role", "created",
                                owner=owner)
        return {"role": name, "name": name, **result}
    except _security.Refusal as exc:
        return _rejected(str(exc))
    except Exception:
        return _rejected("Unable to validate principal operation")


def drop_server_role(name, instance_name="MSSQLSERVER", confirm=False):
    """Drop a user-defined server role with explicit confirmation."""
    if confirm is not True:
        return _rejected("Dropping a server role requires confirm=True")
    try:
        result = _direct_change(instance_name, name, "server_role", "removed",
                                absent=True, allow_drop=True)
        return {"role": name, "name": name, **result}
    except _security.Refusal as exc:
        return _rejected(str(exc))
    except Exception:
        return _rejected("Unable to validate principal operation")


def manage_principal(name, kind, database=None, settings={}, instance_name="MSSQLSERVER",
                     action="present", password_profile=None, allow_drop=False, allow_remap=False,
                     allow_remove=False, exact=False, test=True, confirm=False):
    """Preview or reconcile a principal. Return plan only on drift in preview.

    Use action present, absent, enabled, disabled or membership. Keep consent
    flags separate from settings. Only a protected Pillar profile can supply
    a CREATE password. Apply requires test=False and confirm=True. Changes
    report verified steps only, including on an uncertain subsequent write.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_security.manage_principal name=app kind=login test=True
    """
    changes = {}
    phase = "validate"

    def query(sql, params=(), db="master"):
        return _query(sql, params, instance_name, db)["rows"]

    try:
        if type(test) is not bool or type(confirm) is not bool or (not test and not confirm):
            raise _security.Refusal("Writes require test=False and confirm=True")
        _security.ident(name)
        options = _security.requested(kind, settings, action, password_profile, allow_drop,
                                      allow_remap, allow_remove, exact)
        phase = "plan"
        identities = {}
        todo = _security.plan(query, name, kind, database, options, identities)
        if todo and todo[0][2] is None and todo[0][1]["login_type"] == "sql":
            _login_password(name, options.get("password_profile"))
        target = dict(name=name, kind=kind, database=database, instance_name=instance_name)
        if not todo:
            return _operation.outcome("noop", "Principal already in desired state", target=target)
        if test:
            plan = {}
            for key, diff, _ in todo:
                _security.record(plan, key, diff)
            return _operation.outcome("planned", "Principal would change", plan, target=target)
        # Check again after planning (including password preflight). Each
        # subsequent write follows the previous step's full readback.
        if todo and _security.plan(query, name, kind, database, options, identities) != todo:
            raise _security.Refusal("Principal plan changed before execution")
        for index, (key, diff, sql) in enumerate(todo):
            phase = "write"
            if sql is None:
                result = create_login(name, settings={k: v for k, v in diff.items() if k != "name"},
                                      password_profile=password_profile,
                                      instance_name=instance_name, confirm=True)
                if result["status"] == "failed":
                    # The final create-only guard refused before submission.
                    return _operation.outcome("failed", result["comment"], stage="plan",
                                              code="preflight_failed", target=target)
            else:
                result = _run(sql, instance_name, confirm=True, database=database or "master")
            if result.get("result") is not True:
                raise _security.Refusal(f"Principal operation {key} failed; check SQL permissions and profile")
            phase = "readback"
            verify = options
            if sql is None:
                # Presence-only does not constrain an existing login, but CREATE
                # must have produced the expected authentication type and defaults.
                verify = {"login_type": diff["login_type"], "default_database": diff["default_database"]}
                if diff["login_type"] == "sql":
                    verify.update(check_policy=diff["check_policy"], check_expiration=diff["check_expiration"])
            if key == "removed":
                identities.pop((database, name))
            elif kind == "user" and key == "updated" and "login_name" in diff:
                # ALTER USER WITH LOGIN changes only the SID of the pinned identity.
                login_identity = identities[None, diff["login_name"]["new"]]
                identities[database, name] = identities[database, name]._replace(sid=login_identity.sid)
            remaining = _security.plan(query, name, kind, database, verify, identities,
                                       created=key == "created")
            if remaining != todo[index + 1:]:
                raise _security.Refusal(f"Readback mismatch after {key}; inspect principal before retry")
            _security.record(changes, key, diff)
        return _operation.outcome("applied", "Principal changes verified", changes, target=target)
    except Exception as exc:
        error = str(exc) if isinstance(exc, _security.Refusal) else (
            "Principal query or change failed; inspect SQL metadata and authority"
        )
        if phase in ("write", "readback"):
            return _operation.outcome("uncertain", error + "; outcome uncertain, inspect before retrying",
                                      changes, stage=phase, target=target)
        code = "invalid_argument" if phase == "validate" else "planning_failed"
        return _operation.outcome("failed", error, code=code, stage=phase)
