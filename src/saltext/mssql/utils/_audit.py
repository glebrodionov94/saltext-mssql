"""SQL Audit catalog, validation and ordered DDL."""

import ntpath
import os
import re
from contextlib import closing

from saltext.mssql.utils._sql import execute_query, quote_identifier


class Refusal(ValueError):
    """Safe user-facing preflight failure."""


def snapshot(conn):
    def rows(sql):
        return execute_query(conn, sql)["rows"]

    data, = rows("""
        SELECT CAST(SERVERPROPERTY('ProductMajorVersion') AS int) AS major,
               CAST(SERVERPROPERTY('EngineEdition') AS int) AS engine,
               CAST(SERVERPROPERTY('Edition') AS nvarchar(128)) AS edition,
               IS_SRVROLEMEMBER('sysadmin') AS is_admin
    """)
    if data["is_admin"] != 1:
        raise Refusal("Complete audit inventory requires sysadmin")
    dbs = rows("SELECT name, state_desc FROM sys.databases ORDER BY database_id")
    if not dbs or any(db["state_desc"] != "ONLINE" for db in dbs):
        raise Refusal("All databases must be online for dependency checks")
    data["databases"] = [db["name"] for db in dbs]
    items = rows("""
        SELECT a.name, CONVERT(char(36),a.audit_guid) AS guid, a.type_desc AS destination,
               a.is_state_enabled AS enabled, f.log_file_path AS target, s.status_desc AS runtime
        FROM sys.server_audits AS a
        LEFT JOIN sys.server_file_audits AS f ON f.audit_id=a.audit_id
        LEFT JOIN sys.dm_server_audit_status AS s ON s.audit_id=a.audit_id ORDER BY a.name
    """)
    for item in items:
        item.update(scope="audit", database=None)
    audits = {item["guid"]: item["name"] for item in items}
    for database in [None, *data["databases"]]:
        scope = "database" if database else "server"
        prefix = quote_identifier(database or "master") + ".sys." + scope
        specs = {}
        for row in rows(f"""
            SELECT s.name, CONVERT(char(36),s.audit_guid) AS guid,
                   s.is_state_enabled AS enabled, d.audit_action_name AS action_name,
                   d.is_group, d.class_desc, d.major_id, d.minor_id, d.audited_principal_id
            FROM {prefix}_audit_specifications AS s
            LEFT JOIN {prefix}_audit_specification_details AS d
              ON d.{scope}_specification_id=s.{scope}_specification_id
            ORDER BY s.name, d.audit_action_name
        """):
            spec = specs.setdefault(row["name"], dict(
                scope=scope, database=database, name=row["name"], enabled=row["enabled"],
                guid=row["guid"], target=audits.get(row["guid"]), actions=[], individual=False,
                details=[],
            ))
            if row["action_name"]:
                spec["actions"].append(row["action_name"].upper())
                if not row["is_group"]:
                    spec["individual"] = True
                    spec["details"].append(row)
        items.extend(specs.values())
    data["items"] = items
    return data


def execute(conn, sql):
    with closing(conn.cursor()) as cursor:
        cursor.execute(sql)
        while cursor.nextset():
            pass


def _directory(value):
    if (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z]:[\\/][A-Za-z0-9_ .\\/-]+", value)
            or len(value) > 230 or any(part.endswith((".", " ")) for part in re.split(r"[\\/]", value))
            or not os.path.isdir(value)):
        raise Refusal("Provide an existing local audit directory")
    return ntpath.normpath(value) + "\\"


def _find(data, scope, database, name):
    for row in data["items"]:
        if row["scope"] == scope and row["database"] == database:
            if row["name"] == name:
                return row
            if row["name"].casefold() == name.casefold():
                raise Refusal("Match the exact catalog name")
    return None


_DATABASE_GROUPS = {
    "DATABASE_OBJECT_ACCESS_GROUP", "DATABASE_OBJECT_CHANGE_GROUP",
    "DATABASE_PRINCIPAL_CHANGE_GROUP", "SCHEMA_OBJECT_ACCESS_GROUP", "SCHEMA_OBJECT_CHANGE_GROUP",
}
_SERVER_GROUPS = _DATABASE_GROUPS | {
    "AUDIT_CHANGE_GROUP", "FAILED_LOGIN_GROUP", "SUCCESSFUL_LOGIN_GROUP", "LOGOUT_GROUP",
}


def _groups(actions):
    if (not isinstance(actions, (tuple, list)) or not actions
            or not all(isinstance(a, str) for a in actions)):
        raise Refusal("Supply a nonempty list of audit groups")
    return {a.strip().upper() for a in actions}


def _incremental(current, scope, target, actions, enabled, ensure, add_groups, remove_groups):
    if scope not in ("server", "database") or ensure != "managed" or actions is not None:
        raise Refusal("Use incremental groups only on managed specifications without actions")
    if not current or current["enabled"] is not False or enabled is not False:
        raise Refusal("An existing disabled specification and enabled=False are required")
    if not target or target != current["target"] or current["individual"]:
        raise Refusal("Require matching target and a group-only specification")
    allowed = _DATABASE_GROUPS if scope == "database" else _SERVER_GROUPS
    added = _groups(add_groups) if add_groups is not None else set()
    removed = _groups(remove_groups) if remove_groups is not None else set()
    if (added | removed) - allowed or added & removed:
        raise Refusal("Unsupported or overlapping audit groups")
    existing = set(current["actions"])
    desired = (existing | added) - removed
    if not desired:
        raise Refusal("Cannot remove all audit groups")
    return sorted(desired), dict(add_groups=sorted(added - existing),
                                 remove_groups=sorted(removed & existing))


def _specification(data, current, name, scope, database, target, actions, enabled,
                   ensure, allow_drop, allow_change, partial):
    if scope == "database":
        if database not in data["databases"] or database in ("master", "tempdb", "model", "msdb"):
            raise Refusal("Specify an existing user database with exact spelling")
    elif scope != "server" or database is not None:
        raise Refusal("Invalid specification scope")
    resource = scope.upper() + " AUDIT SPECIFICATION " + quote_identifier(name)
    if ensure == "absent":
        if not current:
            return []
        if allow_drop is not True:
            raise Refusal("Removal requires allow_drop=True")
        return _ordered(resource, current, [("drop", "DROP " + resource)], False, True)
    if current and ensure == "present":
        return []
    parent = _find(data, "audit", None, target)
    if not parent or parent["destination"] != "FILE" or (
            enabled and (not parent["enabled"] or parent["runtime"] != "STARTED")):
        raise Refusal("Provide a FILE audit enabled before its specification")
    if any(row["scope"] == scope and row["database"] == database and row["name"] != name
           and row["guid"] == parent["guid"] for row in data["items"]):
        raise Refusal("Another specification already uses this audit in this scope")
    allowed = _DATABASE_GROUPS if database else _SERVER_GROUPS
    desired = _groups(actions)
    existing = set(current["actions"]) if current else set()
    if partial:
        # Never pass incremental edits through the suspend/retarget machinery.
        if current["guid"] != parent["guid"] or (desired ^ existing) - allowed:
            raise Refusal("Audit binding or unmanaged groups changed")
    elif (desired | existing) - allowed or (current and current["individual"]):
        raise Refusal("Unsupported or individual audit actions; refusing replacement")
    edits = []
    binding = " FOR SERVER AUDIT " + quote_identifier(target)
    if current and current["guid"] != parent["guid"]:
        edits.append(("retarget", "ALTER " + resource + binding))
    clauses = [f"ADD ({a})" for a in sorted(desired - existing)]
    clauses.extend(f"DROP ({a})" for a in sorted(existing - desired))
    if clauses:
        start = "ALTER " + resource if current else "CREATE " + resource + binding
        edits.append(("actions" if current else "create", start + " " + ", ".join(clauses)))
    if partial:
        return edits
    return _ordered(resource, current, edits, enabled, allow_change)


def _plan(data, current, name, scope, database, target, actions, enabled, ensure,
          allow_drop, allow_change, partial):
    if (data["is_admin"] != 1 or data["major"] < 14 or data["engine"] not in (2, 3)
            or "web" in data["edition"].lower()):
        raise Refusal("Requires sysadmin on SQL Server 2017+ Standard, Developer or Enterprise")
    if ensure not in ("present", "managed", "absent") or type(enabled) is not bool:
        raise Refusal("Invalid ensure or enabled")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,127}", name):
        raise Refusal("Use a simple audit resource name")
    if scope != "audit":
        return _specification(data, current, name, scope, database, target, actions, enabled,
                              ensure, allow_drop, allow_change, partial)
    if database is not None or actions is not None:
        raise Refusal("Invalid audit scope")
    resource = "SERVER AUDIT " + quote_identifier(name)
    if current and current["destination"] != "FILE":
        raise Refusal("Only FILE destinations are manageable")
    if ensure == "absent":
        if not current:
            return []
        if allow_drop is not True:
            raise Refusal("Removal requires allow_drop=True")
        if any(row["scope"] != "audit" and row["guid"] == current["guid"] for row in data["items"]):
            raise Refusal("Dependent specifications exist")
        return _ordered(resource, current, [("drop", "DROP " + resource)], False, True)
    if current and ensure == "present":
        return []
    path = _directory(target)
    edits = []
    if not current or ntpath.normcase(ntpath.normpath(current["target"])) != ntpath.normcase(path[:-1]):
        verb = "ALTER" if current else "CREATE"
        edits.append((verb.lower(), f"{verb} {resource} TO FILE (FILEPATH = '{path}')"))
    return _ordered(resource, current, edits, enabled, allow_change)


def _ordered(resource, current, edits, enabled, consent):
    active = bool(current and current["enabled"])
    if current and (edits or (active and not enabled)) and consent is not True:
        raise Refusal("Disruptive changes require allow_change=True")
    if active and (edits or not enabled):
        edits.insert(0, ("disable", f"ALTER {resource} WITH (STATE = OFF)"))
    if enabled and (not active or edits):
        edits.append(("enable", f"ALTER {resource} WITH (STATE = ON)"))
    return edits


def reconcile(conn, name, scope, database, target, actions, enabled, ensure,
              allow_drop, allow_change, test, add_groups=None, remove_groups=None, allow_remove=False):
    data = snapshot(conn)
    current = _find(data, scope, database, name)
    partial = add_groups is not None or remove_groups is not None or allow_remove is not False
    delta = {}
    if partial:
        if remove_groups is not None and allow_remove is not True:
            raise Refusal("Removing groups requires allow_remove=True")
        if remove_groups is None and allow_remove is not False:
            raise Refusal("allow_remove requires remove_groups")
        actions, delta = _incremental(current, scope, target, actions, enabled, ensure,
                                      add_groups, remove_groups)
    args = (name, scope, database, target, actions, enabled, ensure, allow_drop, allow_change, partial)
    steps = _plan(data, current, *args)
    if not steps:
        if (scope == "audit" and current and current["enabled"]
                and current["runtime"] != "STARTED"):
            raise Refusal("Audit enabled but runtime is not STARTED")
        return dict(result=True, changes={}, enabled=current and current["enabled"],
                    comment="Audit resource already satisfied")
    if test:
        return dict(result=None, changes={"planned": [label for label, _ in steps], **delta},
                    comment="Audit preview only")
    completed = []
    changes = dict(completed=completed, enabled=None)
    failed = None
    for label, sql in steps:
        try:
            if database:
                statement = sql.replace("'", "''")
                sql = f"EXEC {quote_identifier(database)}.sys.sp_executesql N'{statement}'"
            execute(conn, sql)
        except Exception:
            failed = label
            break
        completed.append(label)
    try:
        final = snapshot(conn)
        row = _find(final, scope, database, name)
        changes["enabled"] = row and row["enabled"]
        if scope == "audit" and row and row["enabled"]:
            changes["runtime"] = row["runtime"]
            if row["runtime"] != "STARTED" and not failed:
                failed = "startup"
        if partial and (not row or row["guid"] != current["guid"] or row["target"] != target
                        or row["enabled"] is not False or row["individual"]):
            raise Refusal("Specification changed during verification")
        verify = list(args)
        if ensure == "present":
            verify[6] = "managed"
        if not failed and not _plan(final, row, *verify):
            changes.update(delta)
            return dict(result=True, changes=changes, comment="Verified audit configuration")
    except Exception:
        pass
    return dict(result=False, changes=changes,
                error=f"Audit {failed or 'verification'} failed; inspect before retrying")
