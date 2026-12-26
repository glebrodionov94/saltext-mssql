"""Plan changes to direct SQL Server permissions on exactly one securable."""

import re
from collections.abc import Mapping
from dataclasses import dataclass

from saltext.mssql.utils._sql import execute_query
from saltext.mssql.utils._sql import quote_identifier

_CLASSES = {"server": 100, "database": 0, "schema": 3, "object": 1, "endpoint": 105}
_STATES = {"G": "grant", "W": "grant_with_grant", "D": "deny"}
_OBJECT_TYPES = {"U": "Table", "V": "View", "P": "StoredProcedure", "PC": "StoredProcedure"}
_GROUPS = {"grant": "grant", "deny": "deny", "grantwithgrant": "grant_with_grant"}
_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9]*(?: [A-Za-z0-9]+)*")


def _identifier(value, label):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{label} must be a non-empty SQL identifier")
    if len(value.encode("utf-16-le")) > 256:
        raise ValueError(f"{label} exceeds 128 UTF-16 code units")
    return quote_identifier(value)


@dataclass(frozen=True)
class Target:
    """The public API takes each name separately, including names containing dots."""

    scope: str
    principal: str
    database: str | None = None
    schema_name: str | None = None
    object_name: str | None = None
    endpoint: str | None = None
    object_type: str | None = None

    def __post_init__(self):
        if self.scope not in _CLASSES:
            raise ValueError("scope must be server, database, schema, object or endpoint")
        _identifier(self.principal, "principal")
        for key, required in (
            ("database", not self.server_level),
            ("schema_name", self.scope in ("schema", "object")),
            ("object_name", self.scope == "object"),
            ("endpoint", self.scope == "endpoint"),
        ):
            value = getattr(self, key)
            if required:
                _identifier(value, key)
            elif value is not None:
                raise ValueError(f"{key} is not valid for {self.scope} permissions")
        if self.object_type is not None and (
            self.scope != "object" or self.object_type not in _OBJECT_TYPES.values()
        ):
            raise ValueError("object_type must be Table, View or StoredProcedure for object scope")

    @property
    def server_level(self):
        return self.scope in ("server", "endpoint")

    @property
    def securable(self):
        if self.scope == "endpoint":
            return quote_identifier(self.endpoint)
        if self.scope == "schema":
            return quote_identifier(self.schema_name)
        if self.scope == "object":
            return quote_identifier(self.schema_name) + "." + quote_identifier(self.object_name)
        return None

    @property
    def on_clause(self):
        if self.securable is None:
            return ""
        return f" ON {self.scope.upper()}::{self.securable}"

    @property
    def catalog(self):
        return "sys.server_permissions" if self.server_level else "sys.database_permissions"


def _rows(conn, sql, *params):
    return execute_query(conn, sql, params)["rows"]


def _one(conn, sql, *params):
    rows = _rows(conn, sql, *params)
    if len(rows) != 1:
        raise ValueError("SQL principal or securable does not exist or is not visible")
    return rows[0]


def check_visibility(conn, target):
    """Do not interpret a filtered catalog as evidence that permissions are absent."""
    server = _one(
        conn,
        """SELECT CAST(SERVERPROPERTY('ProductMajorVersion') AS int) AS major,
                  CAST(SERVERPROPERTY('EngineEdition') AS int) AS engine""",
    )
    if (server["major"] or 0) < 11 or server["engine"] not in (2, 3, 4):
        raise ValueError("Requires a local SQL Server 2012 or later Database Engine")
    visibility = "SECURITY DEFINITION" if server["major"] >= 16 else "DEFINITION"
    if target.server_level:
        required = "VIEW ANY " + visibility
        row = _one(conn, "SELECT HAS_PERMS_BY_NAME(NULL, NULL, ?) AS visible", required)
    else:
        required = "VIEW " + visibility
        row = _one(
            conn,
            """SELECT HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', ?) AS visible
               WHERE DB_ID(?) = DB_ID()""",
            required,
            target.database,
        )
    if row["visible"] != 1:
        raise PermissionError(f"{required} is required to inspect direct permissions")


def resolve(conn, target):
    """Resolve names under SQL Server's collation, without parsing multipart identifiers."""
    principals = "sys.server_principals" if target.server_level else "sys.database_principals"
    principal = _one(
        conn, f"SELECT principal_id FROM {principals} WHERE name = ?", target.principal
    )
    major_id = 0
    kind = None
    if target.scope == "endpoint":
        major_id = _one(
            conn, "SELECT endpoint_id FROM sys.endpoints WHERE name = ?", target.endpoint
        )["endpoint_id"]
    elif target.scope == "schema":
        major_id = _one(
            conn, "SELECT schema_id FROM sys.schemas WHERE name = ?", target.schema_name
        )["schema_id"]
    elif target.scope == "object":
        obj = _one(
            conn,
            """SELECT o.object_id, o.type FROM sys.objects AS o
               JOIN sys.schemas AS s ON o.schema_id = s.schema_id
               WHERE s.name = ? AND o.name = ? AND o.is_ms_shipped = 0""",
            target.schema_name,
            target.object_name,
        )
        kind = _OBJECT_TYPES.get(obj["type"].strip())
        if not kind or (target.object_type and kind != target.object_type):
            raise ValueError("Unsupported or mismatched object type")
        major_id = obj["object_id"]
    return principal["principal_id"], major_id, kind


def snapshot(conn, target, ids):
    """Keep column exceptions separate. Never collapse multiple grantors into one."""
    principal_id, major_id, _ = ids
    rows = _rows(
        conn,
        f"""SELECT permission_name, state, minor_id, grantor_principal_id
            FROM {target.catalog}
            WHERE class = ? AND major_id = ? AND grantee_principal_id = ?""",
        _CLASSES[target.scope],
        major_id,
        principal_id,
    )
    current = {}
    columns = set()
    for row in rows:
        name = row["permission_name"]
        if row["minor_id"] != 0:
            columns.add((name, row["minor_id"], row["state"], row["grantor_principal_id"]))
            continue
        if name in current or row["state"] not in _STATES:
            raise ValueError(f"Ambiguous grantors or unsupported state for {name}")
        current[name] = _STATES[row["state"]]
    return current, columns


def available(conn, target, kind):
    """Use only canonical names returned by this engine for the requested class."""
    rows = _rows(
        conn,
        "SELECT permission_name FROM sys.fn_builtin_permissions(?)",
        target.scope.upper(),
    )
    names = {}
    for row in rows:
        name = row["permission_name"]
        if not _TOKEN.fullmatch(name) or name in ("ALL", "ALL PRIVILEGES"):
            continue
        if target.scope == "endpoint" and name != "CONNECT":
            continue
        if kind:
            if name == "RECEIVE" or (name == "EXECUTE" and kind != "StoredProcedure"):
                continue
            if kind == "StoredProcedure" and name in (
                "SELECT", "UPDATE", "DELETE", "INSERT", "REFERENCES", "VIEW CHANGE TRACKING"
            ):
                continue
            if kind == "View" and name == "VIEW CHANGE TRACKING":
                continue
        names[name.replace(" ", "").upper()] = name
    if not names:
        raise ValueError("No supported permissions were reported for this scope")
    return names


def _canonical(value, names):
    if not isinstance(value, str) or not _TOKEN.fullmatch(value):
        raise ValueError("Expected a permission name, not a SQL expression")
    key = value.replace(" ", "").upper()
    if key not in names:
        raise ValueError(f"Unsupported permission for this target: {value}")
    return names[key]


def _groups(mapping, names, allow_revoke=False):
    if not isinstance(mapping, Mapping):
        raise ValueError("Permission groups must be a mapping of states to lists")
    grouped = {}
    seen = set()
    for group, values in mapping.items():
        key = str(group).replace("_", "").lower()
        state = "revoke" if allow_revoke and key == "revoke" else _GROUPS.get(key)
        if not state or state in grouped or not isinstance(values, (list, tuple)):
            raise ValueError("Unknown, duplicated or non-list permission group")
        grouped[state] = set()
        for value in values:
            permission = _canonical(value, names)
            if permission in seen:
                raise ValueError(f"Duplicate or conflicting permission: {permission}")
            grouped[state].add(permission)
            seen.add(permission)
    return grouped


def changes_for(
    target, current, columns, names, permissions, exclude, exact, allow_revoke, allow_cascade
):
    """Translate DSC include/exclude and exact sets into a minimal, deterministic diff."""
    if not all(isinstance(flag, bool) for flag in (exact, allow_revoke, allow_cascade)):
        raise ValueError("exact, allow_revoke and allow_cascade must be booleans")
    groups = _groups({} if permissions is None else permissions, names, allow_revoke=True)
    exclusions = _groups({} if exclude is None else exclude, names)
    if exact:
        if target.scope == "endpoint" or set(groups) != set(_STATES.values()) or exclusions:
            raise ValueError("exact requires grant, deny and grant_with_grant lists only")
        if not allow_revoke:
            raise ValueError("exact requires allow_revoke=True")
    elif not any(groups.values()) and not any(exclusions.values()):
        raise ValueError("Specify at least one permission")
    desired = {
        permission: None if state == "revoke" else state
        for state, values in groups.items()
        for permission in values
    }
    for state, values in exclusions.items():
        for permission in values:
            if permission in desired:
                raise ValueError(f"Conflicting inclusion and exclusion: {permission}")
            if current.get(permission) == state:
                desired[permission] = None
    if exact:
        for permission in current:
            desired.setdefault(_canonical(permission, names), None)
    if target.scope == "endpoint":
        # A stronger grant already includes CONNECT. Removing a grant must not lift a DENY.
        if current.get("CONNECT") == "grant_with_grant" and desired == {"CONNECT": "grant"}:
            return {}
        if current.get("CONNECT") == "deny" and desired == {"CONNECT": None}:
            return {}
    changes = {}
    for permission, new in sorted(desired.items()):
        old = current.get(permission)
        if old == new:
            continue
        if any(col[0] == permission for col in columns):
            raise ValueError(f"Resolve column-level exceptions for {permission} first")
        if new is None and not allow_revoke:
            raise ValueError("Removing direct permissions requires allow_revoke=True")
        if old == "grant_with_grant" and not allow_cascade:
            raise ValueError(f"Changing {permission} requires allow_cascade=True")
        changes[permission] = {"old": old, "new": new}
    return changes


def check_authority(conn, target, ids, changes):
    """Require control or an explicit grant option for additive grants."""
    if target.scope == "server":
        row = _one(conn, "SELECT HAS_PERMS_BY_NAME(NULL, NULL, 'CONTROL SERVER') AS allowed")
    elif target.scope == "database":
        row = _one(conn, "SELECT HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'CONTROL') AS allowed")
    else:
        row = _one(
            conn,
            "SELECT HAS_PERMS_BY_NAME(?, ?, 'CONTROL') AS allowed",
            target.securable if target.scope == "object" else target.endpoint or target.schema_name,
            target.scope.upper(),
        )
    if row["allowed"] == 1:
        return
    if target.scope == "endpoint":
        row = _one(conn, "SELECT HAS_PERMS_BY_NAME(NULL, NULL, 'ALTER ANY ENDPOINT') AS allowed")
        if row["allowed"] == 1:
            return
    actor = "SUSER_ID()" if target.server_level else "USER_ID()"
    delegated = _rows(
        conn,
        f"""SELECT permission_name FROM {target.catalog}
            WHERE class = ? AND major_id = ? AND minor_id = 0
            AND grantee_principal_id = {actor} AND state = 'W'""",
        _CLASSES[target.scope],
        ids[1],
    )
    granted = {row["permission_name"] for row in delegated}
    for name, change in changes.items():
        if (
            name not in granted
            or change["new"] not in ("grant", "grant_with_grant")
            or change["old"] not in (None, "grant")
        ):
            raise PermissionError(f"Insufficient authority to change {name} on this target")


def statements(target, changes):
    """Render only validated catalog permissions, constant keywords and quoted names."""
    principal = quote_identifier(target.principal)
    for name, change in changes.items():
        old, new = change["old"], change["new"]
        resource = name + target.on_clause
        if old == "grant_with_grant" and new == "grant":
            yield f"REVOKE GRANT OPTION FOR {resource} FROM {principal} CASCADE"
            continue
        if new is None or old == "grant_with_grant":
            suffix = " CASCADE" if old == "grant_with_grant" else ""
            yield f"REVOKE {resource} FROM {principal}{suffix}"
        if new == "deny":
            yield f"DENY {resource} TO {principal}"
        elif new in ("grant", "grant_with_grant"):
            suffix = " WITH GRANT OPTION" if new == "grant_with_grant" else ""
            yield f"GRANT {resource} TO {principal}{suffix}"
