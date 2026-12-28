"""Narrow catalog queries for advanced identities on the local Database Engine."""

import contextlib
import re

from saltext.mssql.utils import _operation
from saltext.mssql.utils import _sql
from saltext.mssql.utils._security import Refusal, ident

_TYPES = {"S": "sql", "U": "windows", "G": "windows_group",
          "C": "certificate", "K": "asymmetric_key"}
_CONTEXT = """DB_NAME() AS db,
    CONVERT(int, SERVERPROPERTY('ProductMajorVersion')) AS major,
    CONVERT(int, SERVERPROPERTY('EngineEdition')) AS edition"""


def _one(conn, database, sql, params=()):
    rows = _sql.execute_query(conn, sql, params)["rows"]
    if len(rows) != 1:
        raise Refusal("Identity missing, ambiguous or not visible")
    row = rows[0]
    if row["db"] != (database or "master"):
        raise Refusal("Unexpected database context or spelling")
    if row["major"] not in (14, 15, 16, 17) or row["edition"] not in (2, 3, 4):
        raise Refusal("Unsupported Database Engine version or edition")
    return row


def inspect_principal(conn, database, instance_name, name, expected_type, expected_sid,
                      expected_source, expected_language):
    ident(name)
    catalog = "database_principals" if database else "server_principals"
    row = _one(conn, database, f"""
        SELECT {_CONTEXT}, p.name, p.type, p.principal_id,
               CONVERT(varchar(172), p.sid, 1) AS sid,
               p.default_language_name AS default_language,
               COALESCE(c.name, k.name) AS source
        FROM sys.{catalog} AS p
        LEFT JOIN sys.certificates AS c ON p.type = 'C' AND c.sid = p.sid
        LEFT JOIN sys.asymmetric_keys AS k ON p.type = 'K' AND k.sid = p.sid
        WHERE p.name = ?""", (name,))
    kind = _TYPES.get(row["type"])
    if row["name"] != name or not kind or (expected_type is not None and kind != expected_type):
        raise Refusal("Principal name or type mismatch")
    if not re.fullmatch(r"0x(?:[a-fA-F0-9]{2}){1,85}", row["sid"] or ""):
        raise Refusal("Principal SID missing or invalid")
    if row["type"] in ("C", "K") and not row["source"]:
        raise Refusal("No visible signing source for this SID")
    if expected_language is not None and row["default_language"] != expected_language:
        raise Refusal("Default language mismatch")
    if expected_sid is not None and (not isinstance(expected_sid, str)
                                     or row["sid"].lower() != expected_sid.lower()):
        raise Refusal("SID mismatch")
    if expected_source is not None and row["source"] != expected_source:
        raise Refusal("Signing source mismatch")
    settings = None
    if database is None and kind == "sql" and row["principal_id"] > 1:
        try:
            validate_language(name, row["default_language"], row["sid"], True, False)
        except Refusal:
            pass
        else:
            settings = {"language": row["default_language"]}
    scope = {"instance_name": instance_name}
    if database is not None:
        scope["database"] = database
    return {"result": True, "exists": True, "item": {
        "id": {"name": name}, "scope": scope,
        "state": {"type": kind, "sid": row["sid"], "source": row["source"],
                  "default_language": row["default_language"]}, "settings": settings}}


def impersonation(conn, database, name):
    if name is None and database is None:
        scope = "server"
        row = _one(conn, None, f"""SELECT {_CONTEXT},
            HAS_PERMS_BY_NAME(NULL, NULL, 'IMPERSONATE ANY LOGIN') AS allowed""")
    else:
        ident(name)
        scope, catalog = ("user", "database_principals") if database else ("login", "server_principals")
        # Check the effective permission on this exact principal. A broader
        # server permission must not override a specific denial here.
        row = _one(conn, database, f"""
            SELECT {_CONTEXT}, p.name, p.type,
                   HAS_PERMS_BY_NAME(p.name, '{scope.upper()}', 'IMPERSONATE') AS allowed
            FROM sys.{catalog} AS p WHERE p.name = ?""", (name,))
        if row["name"] != name or row["type"] not in ("S", "U"):
            raise Refusal("Expected an exact individual SQL or Windows principal")
    if row["allowed"] not in (0, 1):
        raise Refusal("Effective permission unknown")
    return {"result": True, "scope": scope, "allowed": bool(row["allowed"])}


def validate_language(name, language, expected_sid, test, confirm):
    if type(test) is not bool or type(confirm) is not bool or (not test and not confirm):
        raise Refusal("Use boolean flags; applying a language requires confirm=True")
    ident(name)
    ident(language)
    if name.startswith("##"):
        raise Refusal("System logins are not supported")
    if not isinstance(expected_sid, str) or not re.fullmatch(r"0x[0-9A-Fa-f]{32}", expected_sid):
        raise Refusal("Expected a quoted 16-byte SQL login SID including 0x")


def _login(conn, name, language, expected_sid):
    row = _one(conn, None, f"""
        SELECT {_CONTEXT}, p.name, p.type, p.principal_id,
               CONVERT(varchar(172), p.sid, 1) AS sid,
               CONVERT(char(23), p.create_date, 121) AS create_date,
               p.default_language_name AS default_language, l.name AS requested,
               HAS_PERMS_BY_NAME(NULL, NULL, 'ALTER ANY LOGIN') AS can_alter
        FROM sys.server_principals AS p
        CROSS JOIN sys.syslanguages AS l
        WHERE p.name = ? AND l.name = ?""", (name, language))
    if (row["name"] != name or row["type"] != "S" or row["principal_id"] <= 1
            or (row["sid"] or "").lower() != expected_sid.lower()):
        raise Refusal("Expected an existing non-system SQL login with the pinned SID")
    if not isinstance(row["create_date"], str) or not row["create_date"].strip():
        raise Refusal("Missing login creation timestamp")
    if row["requested"] != language or not row["default_language"]:
        raise Refusal("Expected visible canonical language names")
    return row


def manage_language(conn, name, language, expected_sid, test, progress):
    before = _login(conn, name, language, expected_sid).copy()
    old = before["default_language"]
    if old == language:
        return _operation.outcome("noop", "Login language already matches")
    if before["can_alter"] != 1:
        raise Refusal("Language changes require ALTER ANY LOGIN")
    changes = {"default_language": {"old": old, "new": language}}
    if test:
        return _operation.outcome("planned", "Login language would change", changes)

    # Recheck at the write boundary, not just at plan time. This is not a
    # metadata lock: the operator must exclude concurrent administration.
    statement = f"""
        IF NOT EXISTS (
            SELECT 1 FROM sys.server_principals AS p
            WHERE p.name = ? AND p.type = 'S' AND p.principal_id = ?
              AND p.sid = CONVERT(varbinary(16), CONVERT(varchar(34), ?), 1)
              AND CONVERT(char(23), p.create_date, 121) = ?
              AND p.default_language_name = ?
        ) THROW 50000, 'Login identity or language drifted', 1;
        ALTER LOGIN {ident(name)} WITH DEFAULT_LANGUAGE = {ident(language)};"""
    params = (name, before["principal_id"], expected_sid, before["create_date"], old)
    cursor = conn.cursor()
    try:
        with contextlib.closing(cursor):
            progress["stage"] = "write"
            cursor.execute(statement, params)
            while cursor.nextset():
                pass
        progress["stage"] = "readback"
        after = _login(conn, name, language, expected_sid)
    except Exception:
        raise Refusal("Login language change not verified; inspect before retrying") from None
    if (after["principal_id"] != before["principal_id"]
            or after["create_date"] != before["create_date"]
            or after["default_language"] != language):
        raise Refusal("Login or language verification failed; inspect before retrying")
    progress.update(stage="cleanup", confirmed=changes)
    return _operation.outcome("applied", "Login language verified", changes)
