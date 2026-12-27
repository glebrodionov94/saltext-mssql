"""Private principal catalog and minimal direct-change planner."""

from saltext.mssql.utils._sql import quote_identifier


class Refusal(ValueError):
    """Safe diagnostic without driver text or secret data."""


def ident(name):
    if (not isinstance(name, str) or not name.strip() or name != name.strip()
            or "\x00" in name or len(name.encode("utf-16le")) > 256):
        raise Refusal("Expected a non-empty SQL identifier of at most 128 characters")
    return quote_identifier(name)


def inspect_scope(query, database, server):
    if server:
        rows = query("SELECT HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW ANY DEFINITION') AS visible")
    else:
        rows = query("""SELECT HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'VIEW DEFINITION')
                        AS visible WHERE DB_ID(?) = DB_ID()""", (database,), database)
    if len(rows) != 1 or rows[0]["visible"] != 1:
        raise Refusal("Insufficient metadata visibility: require VIEW [ANY] DEFINITION")


def lookup(query, name, database=None):
    ident(name)
    if database is None:
        sql = """SELECT p.name, p.type, p.principal_id, p.is_fixed_role, p.is_disabled,
                   p.default_database_name, s.is_policy_checked, s.is_expiration_checked,
                   o.name AS owner
                 FROM sys.server_principals p
                 LEFT JOIN sys.sql_logins s ON p.principal_id = s.principal_id
                 LEFT JOIN sys.server_principals o ON p.owning_principal_id = o.principal_id
                 WHERE p.name = ?"""
    else:
        sql = """SELECT p.name, p.type, p.principal_id, p.is_fixed_role, p.default_schema_name,
                   p.authentication_type, s.name AS login_name, o.name AS owner
                 FROM sys.database_principals p
                 LEFT JOIN sys.server_principals s ON p.sid = s.sid AND s.type IN ('S','G','U')
                 LEFT JOIN sys.database_principals o ON p.owning_principal_id = o.principal_id
                 WHERE p.name = ?"""
    rows = query(sql, (name,), database or "master")
    if not rows:
        return None
    if len(rows) != 1 or rows[0]["name"] != name:
        raise Refusal("Ambiguous principal or catalog name spelling differs")
    return rows[0]


def login_plan(name, row, options):
    kind = options.get("login_type")
    if kind is not None:
        kind = str(kind).lower()
        if kind not in ("windows", "sql"):
            raise Refusal("login_type must be windows or sql")
    actual = ("sql" if row["type"] == "S" else "windows") if row else kind or "windows"
    if kind and actual != kind:
        raise Refusal("Cannot change login type")
    defaults = {"default_database": "master", "check_policy": True, "check_expiration": False}
    columns = {"default_database": "default_database_name", "check_policy": "is_policy_checked",
               "check_expiration": "is_expiration_checked"}
    values = {}
    changes = {}
    clauses = []
    for key, column in columns.items():
        old = row.get(column) if row else defaults[key]
        new = options.get(key)
        if new is None:
            values[key] = old
            continue
        if key == "default_database":
            literal = ident(new)
        else:
            if actual != "sql" or type(new) is not bool:
                raise Refusal("Policy and expiration require SQL logins and boolean values")
            literal = "ON" if new else "OFF"
        values[key] = new
        if old is None:
            raise Refusal("Login properties not visible")
        if new != old:
            changes[key] = {"old": old, "new": new}
            clauses.append(f"{key.upper()} = {literal}")
    if actual == "sql" and any(options.get(k) is not None for k in ("check_policy", "check_expiration")):
        if values["check_policy"] is None or values["check_expiration"] is None:
            raise Refusal("Policy and expiration metadata must both be visible")
    if actual == "sql" and values["check_expiration"] and not values["check_policy"]:
        raise Refusal("Disabling policy requires expiration off; manage both explicitly")
    if not row:
        # Only the CREATE boundary may retrieve a password, never the plan.
        return [("created", {"name": name, "login_type": actual, **values}, None)]
    if not changes:
        return []
    return [("updated", changes, f"ALTER LOGIN {ident(name)} WITH " + ", ".join(clauses))]


def user_plan(query, name, row, options):
    login = options.get("login_name")
    schema = options.get("default_schema")
    if login is not None:
        inspect_scope(query, None, True)
        target = lookup(query, login)
        if not target or target["type"] not in ("S", "G", "U"):
            raise Refusal("Missing or incompatible target login")
        if row and (target["type"] != row["type"] or row["authentication_type"] not in (1, 3)):
            raise Refusal("Cannot change authentication type or map contained/loginless users")
    if not row:
        sql = f"CREATE USER {ident(name)}"
        sql += f" FOR LOGIN {ident(login)}" if login is not None else " WITHOUT LOGIN"
        if schema is not None:
            sql += f" WITH DEFAULT_SCHEMA = {ident(schema)}"
        return [("created", {"name": name, "login": login, "schema": schema}, sql)]
    changes = {}
    clauses = []
    if login is not None and row["login_name"] != login:
        if options.get("allow_remap") is not True:
            raise Refusal("Remapping requires allow_remap=True")
        clauses.append(f"LOGIN = {ident(login)}")
        changes["login"] = {"old": row["login_name"], "new": login}
    if schema is not None and row["default_schema_name"] != schema:
        clauses.append(f"DEFAULT_SCHEMA = {ident(schema)}")
        changes["default_schema"] = {"old": row["default_schema_name"], "new": schema}
    if not changes:
        return []
    return [("updated", changes, f"ALTER USER {ident(name)} WITH " + ", ".join(clauses))]


def direct_members(query, row, database):
    if not row:
        return set()
    scope = "database" if database else "server"
    rows = query(f"""SELECT p.name FROM sys.{scope}_role_members rm
                     LEFT JOIN sys.{scope}_principals p ON p.principal_id = rm.member_principal_id
                     WHERE rm.role_principal_id = ?""", (row["principal_id"],), database or "master")
    if any(not item["name"] for item in rows):
        raise Refusal("Incomplete membership visibility")
    return {item["name"] for item in rows}


def role_plan(query, name, row, database, options, noun):
    owner = options.get("owner")
    members = direct_members(query, row, database)
    todo = []
    if not row and options.get("membership_only"):
        raise Refusal("Role does not exist")
    if owner is not None:
        target = lookup(query, owner, database)
        if not target or owner == name or target["type"] not in ("S", "G", "U", "R"):
            raise Refusal("Invalid role owner")
    if not row:
        clause = f" AUTHORIZATION {ident(owner)}" if owner is not None else ""
        todo.append(("created", {"name": name, "owner": owner}, f"CREATE {noun} {ident(name)}{clause}"))
    elif owner is not None and row["owner"] != owner:
        if not row["owner"] or row["is_fixed_role"]:
            raise Refusal("Fixed role or owner not visible")
        # ALTER AUTHORIZATION can discard permissions ON (not granted TO) a role.
        scope, class_id = ("database", 4) if database else ("server", 101)
        if query(f"SELECT 1 FROM sys.{scope}_permissions WHERE class = ? AND major_id = ?",
                 (class_id, row["principal_id"]), database or "master"):
            raise Refusal("Resolve direct permissions ON this role before transferring ownership")
        todo.append(("owner", {"old": row["owner"], "new": owner},
                     f"ALTER AUTHORIZATION ON {noun}::{ident(name)} TO {ident(owner)}"))
    seen = set()
    for key, action in (("members", "ADD"), ("remove_members", "DROP")):
        values = options.get(key)
        if values is None:
            continue
        if not isinstance(values, (tuple, list)):
            raise Refusal("Members must be lists")
        for member in values:
            ident(member)
            if member in seen or name == member:
                raise Refusal("Duplicate, conflicting or recursive role membership")
            seen.add(member)
            if member not in members and any(m.casefold() == member.casefold() for m in members):
                raise Refusal("Member spelling differs from the catalog")
            if (member in members) == (action == "ADD"):
                continue
            if action == "DROP" and options.get("allow_remove") is not True:
                raise Refusal("Removing membership requires allow_remove=True")
            target = lookup(query, member, database)
            if not target or target["type"] not in ("S", "U", "G", "R") or protected(target, database):
                raise Refusal("Missing, protected or incompatible member")
            todo.append((f"{action.lower()}:{member}", {"member": member, "present": action == "ADD"},
                         f"ALTER {noun} {ident(name)} {action} MEMBER {ident(member)}"))
    return todo


def protected(row, database):
    if database:
        return row["principal_id"] <= 4 or row["name"].lower() in ("sys", "information_schema")
    return row["principal_id"] == 1 or row["name"].upper().startswith(
        ("##", "NT SERVICE\\", "NT AUTHORITY\\")
    )


_ROLE_OPTIONS = {"owner", "members", "remove_members", "allow_remove", "membership_only"}
_FIELDS = {
    "login": {"login_type", "check_policy", "check_expiration", "default_database",
              "password_profile", "enabled"},
    "user": {"login_name", "default_schema", "allow_remap"},
    "server_role": _ROLE_OPTIONS,
    "database_role": _ROLE_OPTIONS,
}
_NOUN = {"login": "LOGIN", "user": "USER", "server_role": "SERVER ROLE", "database_role": "ROLE"}


def plan(query, name, kind, database, options):
    ident(name)
    if kind not in _FIELDS or not isinstance(options, dict):
        raise Refusal("Unknown principal kind or invalid options")
    if kind in ("user", "database_role"):
        ident(database)
    elif database is not None:
        raise Refusal("Server principals do not accept a database")
    for flag in ("absent", "allow_drop", "membership_only", "enabled", "allow_remove", "allow_remap"):
        if flag in options and type(options[flag]) is not bool:
            raise Refusal(f"{flag} must be a boolean")
    absent = options.get("absent", False)
    allowed = {"absent", "allow_drop"} if absent else _FIELDS[kind]
    if options.keys() - allowed:
        raise Refusal("Unknown or conflicting principal options")
    inspect_scope(query, database, database is None)
    row = lookup(query, name, database)
    is_role = kind.endswith("_role")
    noun = _NOUN[kind]
    if row and row["type"] not in (("R",) if is_role else ("S", "U", "G")):
        raise Refusal("Wrong principal type")
    if absent:
        if not row:
            return []
        if options.get("allow_drop") is not True:
            raise Refusal("Dropping a principal requires allow_drop=True")
        if is_role and (row["is_fixed_role"] or direct_members(query, row, database)):
            raise Refusal("Cannot drop fixed or nonempty roles")
        todo = [("removed", name, f"DROP {noun} {ident(name)}")]
    elif kind == "login" and "enabled" in options:
        if not row or len(options) != 1:
            raise Refusal("Enable or disable an existing login separately")
        enabled = options["enabled"]
        if enabled != bool(row["is_disabled"]):
            return []
        action = "ENABLE" if enabled else "DISABLE"
        todo = [("enabled", {"old": not enabled, "new": enabled}, f"ALTER LOGIN {ident(name)} {action}")]
    elif kind == "login":
        todo = login_plan(name, row, options)
    elif kind == "user":
        todo = user_plan(query, name, row, options)
    else:
        todo = role_plan(query, name, row, database, options, noun)
    if todo and ((row and protected(row, database)) or name.lower() == "public"):
        raise Refusal("Protected principal")
    return todo


def state(salt, opts, name, kind, instance_name, database=None, **options):
    """Route preview and apply through the same confirmed execution boundary."""
    test = opts.get("test", False)
    result = salt["win_mssql_security.manage_principal"](
        name, kind, database=database, options=options, instance_name=instance_name,
        test=test, confirm=test is False,
    )
    changes = result["changes"]
    ok = result["result"]
    message = "Principal already in desired state"
    if changes:
        message = "Principal would change" if test else "Principal changes verified"
    return {"name": name, "result": None if ok and test and changes else ok,
            "changes": changes, "comment": result.get("error", message)}
