"""SQL Audit catalog, validation and ordered DDL."""

import ntpath
import os
import re
from contextlib import closing
from uuid import UUID

from saltext.mssql.utils import _operation
from saltext.mssql.utils._sql import execute_query, quote_identifier


class Refusal(ValueError):
    """Safe user-facing preflight failure."""


def _require_identity(row, identifier):
    if (type(identifier) is not int or identifier <= 0 or type(row["enabled"]) is not bool
            or not isinstance(row["guid"], str) or not UUID(row["guid"]).int):
        raise Refusal("Incomplete audit identity or state")


def snapshot(conn, *, protected=False):
    def rows(sql):
        result = execute_query(conn, sql)
        columns = result["columns"]
        if (not columns or len(columns) != len(set(columns))
                or any(len(row) != len(columns) for row in result["rows"])):
            raise Refusal("Incomplete audit catalog result")
        return result["rows"]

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
    # Never include filter text or these internal comparison fields in inventory.
    policy = """
        a.audit_id, a.queue_delay, a.on_failure, a.predicate, f.max_file_size,
        f.max_rollover_files, f.max_files, f.reserve_disk_space,
    """ if protected else ""
    items = rows(f"""
        SELECT a.name, {policy} CONVERT(char(36),a.audit_guid) AS guid, a.type_desc AS destination,
               a.is_state_enabled AS enabled, f.log_file_path AS target, s.status_desc AS runtime
        FROM sys.server_audits AS a
        LEFT JOIN sys.server_file_audits AS f ON f.audit_id=a.audit_id
        LEFT JOIN sys.dm_server_audit_status AS s ON s.audit_id=a.audit_id ORDER BY a.name
    """)
    for item in items:
        if protected:
            _require_identity(item, item["audit_id"])
        item.update(scope="audit", database=None)
    audits = {item["guid"]: item["name"] for item in items}
    for database in [None, *data["databases"]]:
        scope = "database" if database else "server"
        prefix = quote_identifier(database or "master") + ".sys." + scope
        specs = {}
        for row in rows(f"""
            SELECT s.name, s.{scope}_specification_id AS spec_id, CONVERT(char(36),s.audit_guid) AS guid,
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
            spec_id = row.pop("spec_id")
            if protected:
                _require_identity(row, spec_id)
                spec["spec_id"] = spec_id
            if row["action_name"]:
                spec["actions"].append(row["action_name"].upper())
                if not row["is_group"]:
                    spec["individual"] = True
                    if protected:
                        # State is checked once on the specification, not per action.
                        row.pop("enabled")
                    spec["details"].append(row)
        items.extend(specs.values())
    data["items"] = items
    return data


def execute(conn, sql):
    with closing(conn.cursor()) as cursor:
        cursor.execute(sql)
        while cursor.nextset():
            pass


def _directory(value, *, check_exists=True):
    if (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z]:[\\/][A-Za-z0-9_ .\\/-]+", value)
            or len(value) > 230 or any(part.endswith((".", " ")) for part in re.split(r"[\\/]", value))
            or (check_exists and not os.path.isdir(value))):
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


def validate_present(scope, target, actions):
    """Validate explicitly supplied creation fields without enforcing drift."""
    if scope == "audit":
        if actions is not None:
            raise Refusal("Invalid audit scope")
        if target is not None:
            _directory(target, check_exists=False)
        return
    if target is not None and (not isinstance(target, str) or not target.strip()
                               or target != target.strip() or "\x00" in target
                               or len(target.encode("utf-16-le")) > 256):
        raise Refusal("Invalid target audit name")
    allowed = _DATABASE_GROUPS if scope == "database" else _SERVER_GROUPS
    if actions is not None and _groups(actions) - allowed:
        raise Refusal("Unsupported audit groups")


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


def _check_step(previous, row, label):
    if label == "drop":
        if row is not None:
            raise Refusal("Resource still present")
        return
    if not row or row["enabled"] is not (label == "enable"):
        raise Refusal("Unexpected resource state")
    if not previous:
        return
    # Only the intended properties may change. In particular, a specification's
    # GUID is its binding, not its own identity, and may change on retarget only.
    mutable = {"enabled", "runtime"}
    if label == "retarget":
        mutable.update(("guid", "target"))
    elif label == "actions":
        mutable.add("actions")
    elif label == "alter":
        mutable.add("target")
    if any(row.get(key) != value for key, value in previous.items() if key not in mutable):
        raise Refusal("Unexpected audit identity or configuration change")


def inventory_item(row, instance_name):
    scope = {"instance_name": instance_name}
    if row["database"] is not None:
        scope["database"] = row["database"]
    identity = dict(name=row["name"], scope=row["scope"])
    settings = {}
    target = row.get("target")
    if target and (row["scope"] != "audit" or row["destination"] == "FILE") and not row.get("individual"):
        try:
            validate_present(row["scope"], target, row.get("actions"))
        except Refusal:
            pass  # Preserve inspect-only actions, never propose a partial replacement.
        else:
            settings.update(target=target, enabled=row["enabled"])
            if "actions" in row:
                settings["actions"] = sorted(set(row["actions"]))
    return dict(id=identity, scope=scope, settings=settings, state=row)


def _difference(old, new, fields):
    result = {}
    for key in fields:
        before, after = old.get(key), new.get(key)
        if key == "actions":
            before = sorted(before) if before is not None else None
            after = sorted(after) if after is not None else None
        if key == "target" and old.get("scope") == "audit" and before and after:
            if ntpath.normcase(ntpath.normpath(before)) == ntpath.normcase(ntpath.normpath(after)):
                continue
        if before != after:
            result[key] = dict(old=before, new=after)
    return result


def close_failure(reply):
    if not reply or reply["status"] in ("noop", "planned"):
        return _operation.outcome("failed", "Audit connection close failed", code="close_failed", stage="close")
    if not reply["result"]:
        return reply
    return _operation.outcome("partial", "Audit connection close failed; inspect before retrying",
                              reply["changes"], progress=reply["progress"], code="close_failed", stage="close")


def reconcile(conn, name, scope, database, target, actions, enabled, ensure,
              allow_drop, allow_change, test, add_groups=None, remove_groups=None, allow_remove=False):
    data = snapshot(conn, protected=True)
    current = _find(data, scope, database, name)
    if enabled is None:
        enabled = current["enabled"] if current else True
    partial = add_groups is not None or remove_groups is not None or allow_remove is not False
    if current and ensure == "managed" and not partial:
        if target is None:
            target = current["target"]
        if scope != "audit" and actions is None:
            actions = current["actions"]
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
        return _operation.outcome("noop", "Audit resource already satisfied", enabled=current and current["enabled"])
    desired = {} if ensure == "absent" else dict(enabled=enabled, target=target)
    if desired and scope != "audit":
        desired["actions"] = sorted(_groups(actions))
    if scope == "audit" and desired:
        desired["target"] = ntpath.normpath(target) + "\\"
    old = current or {}
    fields = ("enabled", "target") if scope == "audit" else ("enabled", "target", "actions")
    difference = _difference(old, desired, fields)
    progress = dict(identity=dict(name=name, scope=scope, database=database),
                    planned=[label for label, _ in steps], attempted=[], completed=[],
                    verified=[], delta=difference)
    if test:
        return _operation.outcome("planned", "Audit preview only", difference,
                                  progress=progress, group_edits=delta)
    completed = progress["completed"]
    observations = {}
    confirmed = {}
    verify = list(args)
    if ensure == "present":
        verify[6] = "managed"
    parent = None
    if scope != "audit" and ensure != "absent":
        parent = _find(data, "audit", None, target)
    if current or parent:
        # DDL resolves names, not the identifiers observed during planning.
        fresh = snapshot(conn, protected=True)
        observed = _find(fresh, scope, database, name)
        if (observed != current or (parent and _find(fresh, "audit", None, target) != parent)
                or _plan(fresh, observed, *args) != steps):
            raise Refusal("Audit configuration changed before execution")
    for index, (label, sql) in enumerate(steps):
        try:
            if database:
                statement = sql.replace("'", "''")
                sql = f"EXEC {quote_identifier(database)}.sys.sp_executesql N'{statement}'"
            progress["attempted"].append(label)
            execute(conn, sql)
        except Exception:
            failed = label
        else:
            completed.append(label)
            failed = None
        observations["enabled"] = None
        try:
            final = snapshot(conn, protected=True)
            row = _find(final, scope, database, name)
            observations["enabled"] = row and row["enabled"]
            if scope == "audit" and row and row["enabled"]:
                observations["runtime"] = row["runtime"]
                if row["runtime"] != "STARTED" and not failed:
                    failed = "startup"
            if failed:
                break
            _check_step(current, row, label)
            if parent and _find(final, "audit", None, target) != parent:
                break
            # Recheck dependencies and refuse a different plan; never replay DDL.
            if _plan(final, row, *verify) != steps[index + 1:]:
                break
            progress["verified"].append(label)
            confirmed = _difference(old, row or {}, fields)
            current = row
        except Exception:
            break
    else:
        return _operation.outcome("applied", "Verified audit configuration", confirmed,
                                  progress=progress, group_edits=delta, **observations)
    return _operation.outcome("partial" if confirmed else "uncertain",
                              f"Audit {failed or 'verification'} failed; inspect before retrying",
                              confirmed, progress=progress, code="unknown_outcome",
                              stage="apply" if failed else "readback", **observations)
