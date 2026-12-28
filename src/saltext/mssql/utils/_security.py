"""Private principal catalog and minimal direct-change planner."""

import datetime
import re
from typing import NamedTuple

from saltext.mssql.utils import _operation
from saltext.mssql.utils._sql import quote_identifier


class Refusal(ValueError):
    """Safe diagnostic without driver text or secret data."""


def ident(name):
    if (not isinstance(name, str) or not name.strip() or name != name.strip()
            or "\x00" in name or len(name.encode("utf-16le")) > 256):
        raise Refusal("Expected a non-empty SQL identifier of at most 128 characters")
    return quote_identifier(name)


def _bit(value):
    if type(value) not in (int, bool) or value not in (0, 1):
        raise Refusal("Missing or invalid principal flag")
    return bool(value)


def inspect_scope(query, database, identities):
    if database is None:
        rows = query("SELECT HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW ANY DEFINITION') AS visible")
    else:
        rows = query("""SELECT HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'VIEW DEFINITION')
                        AS visible, DB_NAME() AS database_name, DB_ID() AS database_id
                        WHERE DB_ID(?) = DB_ID()""", (database,), database)
    if len(rows) != 1 or not _bit(rows[0]["visible"]):
        raise Refusal("Insufficient metadata visibility: require VIEW [ANY] DEFINITION")
    if database is not None:
        db_id = rows[0]["database_id"]
        if (rows[0]["database_name"] != database or type(db_id) is not int or db_id <= 0
                or identities.setdefault((database, None), db_id) != db_id):
            raise Refusal("Missing or mismatched database identity")


class _Identity(NamedTuple):
    principal_id: int
    kind: str
    created: str
    sid: str
    fixed: bool


def lookup(query, name, database, identities):
    ident(name)
    if database is None:
        sql = """SELECT p.name, p.type, p.principal_id, p.sid, p.create_date, p.is_fixed_role, p.is_disabled,
                   p.default_database_name, s.is_policy_checked, s.is_expiration_checked,
                   o.name AS owner
                 FROM sys.server_principals p
                 LEFT JOIN sys.sql_logins s ON p.principal_id = s.principal_id
                 LEFT JOIN sys.server_principals o ON p.owning_principal_id = o.principal_id
                 WHERE p.name = ?"""
    else:
        sql = """SELECT p.name, p.type, p.principal_id, p.sid, p.create_date, p.is_fixed_role, p.default_schema_name,
                   p.authentication_type, s.name AS login_name, o.name AS owner
                 FROM sys.database_principals p
                 LEFT JOIN sys.server_principals s ON p.sid = s.sid AND s.type IN ('S','G','U')
                 LEFT JOIN sys.database_principals o ON p.owning_principal_id = o.principal_id
                 WHERE p.name = ?"""
    rows = query(sql, (name,), database or "master")
    key = (database, name)
    if not rows:
        if key in identities:
            raise Refusal("Principal disappeared during reconciliation")
        return None
    if len(rows) != 1 or rows[0]["name"] != name:
        raise Refusal("Ambiguous principal or catalog name spelling differs")
    row = rows[0]
    if (type(row["principal_id"]) is not int or row["principal_id"] <= 0
            or not isinstance(row["sid"], str) or not row["sid"]
            or not isinstance(row["create_date"], str) or not row["create_date"]):
        raise Refusal("Missing or invalid principal identity")
    # execute_query normalizes SQL varbinary and datetime to hex and ISO text.
    if not re.fullmatch(r"(?:[0-9a-f]{2}){1,85}", row["sid"]):
        raise Refusal("Invalid principal SID")
    try:
        datetime.datetime.fromisoformat(row["create_date"])
    except ValueError:
        raise Refusal("Invalid principal creation time") from None
    fixed = row["type"] == "R" and _bit(row["is_fixed_role"])
    identity = _Identity(row["principal_id"], row["type"], row["create_date"], row["sid"], fixed)
    if identities.setdefault(key, identity) != identity:
        raise Refusal("Principal identity changed during reconciliation")
    return row


def login_plan(name, row, options):
    kind = options.get("login_type")
    if kind is not None:
        kind = str(kind).lower()
        if kind not in ("windows", "sql"):
            raise Refusal("login_type must be windows or sql")
    actual = ("sql" if row["type"] == "S" else "windows") if row else kind or "windows"
    if kind and actual != kind:
        raise Refusal("Cannot change login type")
    if actual != "sql" and options.get("password_profile") is not None:
        raise Refusal("Password and policy require SQL logins")
    defaults = {"default_database": "master", "check_policy": True, "check_expiration": False}
    columns = {"default_database": "default_database_name", "check_policy": "is_policy_checked",
               "check_expiration": "is_expiration_checked"}
    if row and actual == "sql" and any(options.get(k) is not None
                                       for k in ("check_policy", "check_expiration")):
        _bit(row["is_policy_checked"])
        _bit(row["is_expiration_checked"])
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
            old = _bit(old)
            literal = "ON" if new else "OFF"
        values[key] = new
        if old is None:
            raise Refusal("Login properties not visible")
        if new != old:
            changes[key] = {"old": old, "new": new}
            clauses.append(f"{key.upper()} = {literal}")
    if actual == "sql" and values["check_expiration"] and not values["check_policy"]:
        raise Refusal("Disabling policy requires expiration off; manage both explicitly")
    if not row:
        if actual == "windows":
            values = {"default_database": values["default_database"]}
        # Only the CREATE boundary may retrieve a password, never the plan.
        return [("created", {"name": name, "login_type": actual, **values}, None)]
    if not changes:
        return []
    return [("updated", changes, f"ALTER LOGIN {ident(name)} WITH " + ", ".join(clauses))]


def user_plan(query, name, row, options, identities, created):
    login = options.get("login_name")
    schema = options.get("default_schema")
    if login is not None:
        inspect_scope(query, None, identities)
        target = lookup(query, login, None, identities)
        if not target or target["type"] not in ("S", "G", "U"):
            raise Refusal("Missing or incompatible target login")
        if row:
            expected = 1 if target["type"] == "S" else 3
            auth = row["authentication_type"]
            if target["type"] != row["type"] or type(auth) is not int or auth != expected:
                raise Refusal("Cannot change authentication type or map contained/loginless users")
            if (row["login_name"] == login) != (row["sid"] == target["sid"]):
                raise Refusal("Inconsistent login mapping metadata")
    elif row and created:
        auth = row["authentication_type"]
        if row["type"] != "S" or type(auth) is not int or auth != 0 or row["login_name"] is not None:
            raise Refusal("Expected a new user WITHOUT LOGIN")
    if not row:
        sql = f"CREATE USER {ident(name)}"
        sql += f" FOR LOGIN {ident(login)}" if login is not None else " WITHOUT LOGIN"
        if schema is not None:
            sql += f" WITH DEFAULT_SCHEMA = {ident(schema)}"
        return [("created", {"name": name, "login_name": login, "default_schema": schema}, sql)]
    changes = {}
    clauses = []
    if login is not None and row["login_name"] != login:
        if options.get("allow_remap") is not True:
            raise Refusal("Remapping requires allow_remap=True")
        if row["type"] in ("U", "G"):
            # SQL Server can implicitly rename a Windows principal on remap.
            clauses.append(f"NAME = {ident(name)}")
        clauses.append(f"LOGIN = {ident(login)}")
        changes["login_name"] = {"old": row["login_name"], "new": login}
    if schema is not None and row["default_schema_name"] != schema:
        clauses.append(f"DEFAULT_SCHEMA = {ident(schema)}")
        changes["default_schema"] = {"old": row["default_schema_name"], "new": schema}
    if not changes:
        return []
    return [("updated", changes, f"ALTER USER {ident(name)} WITH " + ", ".join(clauses))]


def direct_members(query, row, database):
    if not row:
        return {}
    scope = "database" if database else "server"
    rows = query(f"""SELECT p.name, rm.member_principal_id FROM sys.{scope}_role_members rm
                     LEFT JOIN sys.{scope}_principals p ON p.principal_id = rm.member_principal_id
                     WHERE rm.role_principal_id = ?""", (row["principal_id"],), database or "master")
    if not isinstance(rows, (list, tuple)):
        raise Refusal("Incomplete membership visibility")
    members = {}
    ids = set()
    for item in rows:
        name, member_id = item["name"], item["member_principal_id"]
        ident(name)
        if (type(member_id) is not int or member_id <= 0 or member_id in ids
                or member_id == row["principal_id"] or name in members):
            raise Refusal("Incomplete or ambiguous membership visibility")
        members[name] = member_id
        ids.add(member_id)
    return members


def role_plan(query, name, row, database, options, noun, identities):
    owner = options.get("owner")
    exact = options.get("exact", False)
    if exact:
        if options.get("members") is None or options.get("remove_members") is not None:
            raise Refusal("Exact membership requires members and excludes remove_members")
        if options.get("membership_only") or protected(name, row, database) or (row and row["is_fixed_role"]):
            raise Refusal("Exact membership requires an unprotected user-defined role")
    members = direct_members(query, row, database)
    todo = []
    if options.get("membership_only") and owner is not None:
        raise Refusal("Membership-only operations cannot change ownership")
    if not row and options.get("membership_only"):
        raise Refusal("Role does not exist")
    if owner is not None:
        target = lookup(query, owner, database, identities)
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
        if query(f"SELECT 1 AS permission_on_role FROM sys.{scope}_permissions WHERE class = ? AND major_id = ?",
                 (class_id, row["principal_id"]), database or "master"):
            raise Refusal("Resolve direct permissions ON this role before transferring ownership")
        todo.append(("owner", {"old": row["owner"], "new": owner},
                     f"ALTER AUTHORIZATION ON {noun}::{ident(name)} TO {ident(owner)}"))
    seen = set()
    for key, action in (("members", "ADD"), ("remove_members", "DROP")):
        values = options.get(key)
        if exact and action == "DROP":
            # All requested names have been validated; never depend on SQL row order.
            values = sorted(members.keys() - seen)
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
            target = lookup(query, member, database, identities)
            if member in members and (not target or target["principal_id"] != members[member]):
                raise Refusal("Incomplete membership visibility")
            # A rename between enumeration and lookup can hide an existing edge.
            if target and member not in members and target["principal_id"] in members.values():
                raise Refusal("Role member identity listed under a different name")
            matched = (member in members) == (action == "ADD")
            if matched and not exact:
                continue
            if action == "DROP" and options.get("allow_remove") is not True:
                raise Refusal("Removing membership requires allow_remove=True")
            if not target or target["type"] not in ("S", "U", "G", "R") or protected(member, target, database):
                raise Refusal("Missing, protected or incompatible member")
            if exact and target["type"] == "R" and target["is_fixed_role"]:
                raise Refusal("Exact membership cannot manage fixed role members")
            if matched:
                continue
            todo.append((f"{action.lower()}:{member}", {"member": member, "present": action == "ADD"},
                         f"ALTER {noun} {ident(name)} {action} MEMBER {ident(member)}"))
    if len({member.casefold() for member in seen}) != len(seen):
        raise Refusal("Ambiguous role member spelling")
    if exact and direct_members(query, row, database) != members:
        raise Refusal("Direct membership changed during planning")
    return todo


def protected(name, row, database):
    if name.lower() == "public":
        return True
    if database:
        return (row is not None and row["principal_id"] <= 4) or name.lower() in (
            "dbo", "guest", "sys", "information_schema"
        )
    return (row is not None and row["principal_id"] == 1) or name.upper().startswith(
        ("##", "NT SERVICE\\", "NT AUTHORITY\\")
    )


_ROLE_OPTIONS = {"owner", "members", "remove_members", "allow_remove", "membership_only", "exact"}
_FIELDS = {
    "login": {"login_type", "check_policy", "check_expiration", "default_database",
              "password_profile", "enabled"},
    "user": {"login_name", "default_schema", "allow_remap"},
    "server_role": _ROLE_OPTIONS,
    "database_role": _ROLE_OPTIONS,
}
_NOUN = {"login": "LOGIN", "user": "USER", "server_role": "SERVER ROLE", "database_role": "ROLE"}


def requested(kind, settings, action, password_profile, allow_drop, allow_remap, allow_remove, exact):
    """Keep operation authorizations out of reusable principal settings."""
    if not isinstance(kind, str) or kind not in _FIELDS or not isinstance(settings, dict):
        raise Refusal("Invalid principal kind or settings mapping")
    if any(type(value) is not bool for value in (allow_drop, allow_remap, allow_remove, exact)):
        raise Refusal("Principal operation flags must be booleans")
    if action not in ("present", "absent", "enabled", "disabled", "membership"):
        raise Refusal("Unknown principal action")
    if action == "absent":
        if settings or password_profile is not None or allow_remap or allow_remove or exact:
            raise Refusal("Removal does not accept settings or unrelated controls")
        return {"absent": True, "allow_drop": allow_drop}
    if (allow_drop or (allow_remap and kind != "user")
            or ((allow_remove or exact) and not kind.endswith("_role"))
            or (password_profile is not None and kind != "login")):
        raise Refusal("Unrelated principal operation controls")
    if action in ("enabled", "disabled"):
        if kind != "login" or settings or password_profile is not None:
            raise Refusal("Enable or disable an existing login separately")
        return {"enabled": action == "enabled"}
    if action == "membership" and (not kind.endswith("_role") or not settings or exact or "owner" in settings):
        raise Refusal("Expected direct role membership settings only")
    allowed = _FIELDS[kind] - {"password_profile", "enabled", "allow_remap", "allow_remove", "membership_only", "exact"}
    if settings.keys() - allowed:
        raise Refusal("Unknown principal setting")
    options = dict(settings)
    seen = set()
    for key, value in settings.items():
        if key in ("members", "remove_members"):
            if not isinstance(value, (list, tuple)):
                raise Refusal("Members must be lists")
            for member in value:
                ident(member)
                if member.casefold() in seen:
                    raise Refusal("Ambiguous or duplicate membership")
                seen.add(member.casefold())
        elif key in ("check_policy", "check_expiration"):
            if type(value) is not bool:
                raise Refusal("Policy and expiration require boolean values")
        elif key == "login_type":
            if not isinstance(value, str) or value.lower() not in ("windows", "sql"):
                raise Refusal("login_type must be windows or sql")
        else:
            ident(value)
    if kind == "login":
        if password_profile is not None:
            ident(password_profile)
            options["password_profile"] = password_profile
        if settings.get("login_type", "").lower() == "windows" and (
                {"check_policy", "check_expiration"} & settings.keys() or password_profile is not None):
            raise Refusal("Password and policy require SQL logins")
        if settings.get("check_expiration") and settings.get("check_policy") is False:
            raise Refusal("Expiration requires policy")
    elif kind == "user":
        options["allow_remap"] = allow_remap
    else:
        if exact and ("members" not in settings or "remove_members" in settings):
            raise Refusal("Exact membership requires members and excludes remove_members")
        options.update(allow_remove=allow_remove, exact=exact, membership_only=action == "membership")
    return options


def record(delta, key, diff):
    """Add one planned or independently verified principal step."""
    if key in ("created", "removed"):
        delta["exists"] = {"old": key == "removed", "new": key == "created"}
        if key == "created":
            for field, value in diff.items():
                if field != "name" and value is not None:
                    delta[field] = {"old": None, "new": value}
    elif key == "updated":
        delta.update(diff)
    elif key.startswith(("add:", "drop:")):
        delta.setdefault("members", {})[diff["member"]] = {"old": not diff["present"], "new": diff["present"]}
    else:
        delta[key] = diff


def plan(query, name, kind, database, options, identities, *, created=False):
    ident(name)
    if kind not in _FIELDS or not isinstance(options, dict):
        raise Refusal("Unknown principal kind or invalid options")
    if kind in ("user", "database_role"):
        ident(database)
    elif database is not None:
        raise Refusal("Server principals do not accept a database")
    for flag in ("absent", "allow_drop", "membership_only", "enabled", "allow_remove", "allow_remap",
                 "exact"):
        if flag in options and type(options[flag]) is not bool:
            raise Refusal(f"{flag} must be a boolean")
    absent = options.get("absent", False)
    allowed = {"absent", "allow_drop"} if absent else _FIELDS[kind]
    if options.keys() - allowed:
        raise Refusal("Unknown or conflicting principal options")
    inspect_scope(query, database, identities)
    row = lookup(query, name, database, identities)
    is_role = kind.endswith("_role")
    noun = _NOUN[kind]
    if row and row["type"] not in (("R",) if is_role else ("S", "U", "G")):
        raise Refusal("Wrong principal type")
    if created and is_role and row and row["is_fixed_role"]:
        raise Refusal("Expected a new user-defined role, not a fixed role")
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
        if enabled != _bit(row["is_disabled"]):
            return []
        action = "ENABLE" if enabled else "DISABLE"
        todo = [("enabled", {"old": not enabled, "new": enabled}, f"ALTER LOGIN {ident(name)} {action}")]
    elif kind == "login":
        todo = login_plan(name, row, options)
    elif kind == "user":
        todo = user_plan(query, name, row, options, identities, created)
    else:
        todo = role_plan(query, name, row, database, options, noun, identities)
    if todo and protected(name, row, database):
        raise Refusal("Protected principal")
    return todo


def state(salt, opts, name, kind, instance_name, database=None, **options):
    """Route preview and apply through the same confirmed execution boundary."""
    test = opts.get("test", False)
    if type(test) is not bool:
        return dict(name=name, result=False, changes={}, comment="test must be a boolean")
    try:
        reply = salt["win_mssql_security.manage_principal"](
            name, kind, database=database, instance_name=instance_name,
            test=test, confirm=not test, **options,
        )
    except Exception:
        return dict(name=name, result=False, changes={}, comment="Principal operation failed; inspect before retrying")
    return _operation.state(name, reply, test)


def settings(kind, row):
    """Project present options only, never infer authority or exact membership."""
    mapped = row.pop("mapped_type", None)
    try:
        ident(row["name"])
        if kind == "role":
            ident(row["owner"])
            return {"owner": row["owner"]}
        if kind == "login":
            row["enabled"] = not _bit(row["is_disabled"])
            ident(row["default_database_name"])
            sql = row["login_type"] == "SQL_LOGIN"
            if not sql and row["login_type"] not in ("WINDOWS_LOGIN", "WINDOWS_GROUP"):
                return None
            result = {"login_type": "sql" if sql else "windows",
                      "default_database": row["default_database_name"]}
            if sql:
                result.update(check_policy=_bit(row["is_policy_checked"]),
                              check_expiration=_bit(row["is_expiration_checked"]))
                if result["check_expiration"] and not result["check_policy"]:
                    return None
            return result
        auth, login = row["authentication_type"], row["login_name"]
        expected = {"SQL_USER": (1, "S"), "WINDOWS_USER": (3, "U"), "WINDOWS_GROUP": (3, "G")}
        if type(auth) is not int:
            return None
        if login is None:
            if auth != 0 or row["user_type"] != "SQL_USER":
                return None
        else:
            ident(login)
            if expected.get(row["user_type"]) != (auth, mapped):
                return None
        result = {"login_name": login} if login is not None else {}
        if row["default_schema_name"] is not None:
            ident(row["default_schema_name"])
            result["default_schema"] = row["default_schema_name"]
        return result
    except (Refusal, KeyError):
        return None
