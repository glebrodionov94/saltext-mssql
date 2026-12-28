"""Read, validate and plan database options on one pinned ODBC connection."""

import os
import re
from collections.abc import Mapping
from contextlib import closing
from datetime import datetime

from saltext.mssql.utils._database import valid_default_group, valid_level
from saltext.mssql.utils._sql import execute_query
from saltext.mssql.utils._sql import quote_identifier


class Refusal(ValueError):
    """Fixed safe message, never raw provider or user input."""


def ident(name):
    if (
        not isinstance(name, str)
        or not name
        or name.strip() != name
        or any(ord(c) < 32 for c in name)
        or len(name.encode("utf-16le")) > 256
    ):
        raise Refusal("Invalid SQL identifier")
    return quote_identifier(name)


_SCOPED = (
    "maxdop",
    "legacy_cardinality_estimation",
    "parameter_sniffing",
    "query_optimizer_hotfixes",
)
_OFF_ONLY = ("auto_shrink", "auto_close")
_STATS = ("auto_create_statistics", "auto_update_statistics", "auto_update_statistics_async")


def _scoped(conn):
    rows = execute_query(
        conn,
        """
        SELECT name, CONVERT(int, value) AS value FROM sys.database_scoped_configurations
        WHERE name IN ('MAXDOP', 'LEGACY_CARDINALITY_ESTIMATION', 'PARAMETER_SNIFFING',
                       'QUERY_OPTIMIZER_HOTFIXES')
        """,
    )["rows"]
    result = {}
    for row in rows:
        key, value = row["name"].lower(), row["value"]
        if key in result or key not in _SCOPED:
            raise Refusal("Ambiguous scoped configuration")
        if key == "maxdop" and type(value) is int and 0 <= value <= 32767:
            result[key] = value
        elif key != "maxdop" and value in (0, 1):
            result[key] = bool(value)
        else:
            raise Refusal("Invalid scoped configuration metadata")
    return result


def snapshot(conn, name, instance_name):
    rows = execute_query(
        conn,
        """
        SELECT name, database_id, create_date AS created,
               CONVERT(nvarchar(128), SERVERPROPERTY('ComputerNamePhysicalNetBIOS')) AS host,
               COALESCE(CONVERT(nvarchar(128), SERVERPROPERTY('InstanceName')), N'MSSQLSERVER') AS instance,
               state_desc, is_read_only,
               CASE WHEN HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'VIEW DEFINITION') = 1
                         AND (owner_sid = SUSER_SID() OR HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW ANY DATABASE') = 1)
                    THEN 1 ELSE 0 END AS metadata_visible,
               is_distributor, source_database_id, CONVERT(nvarchar(36), replica_id) AS replica_id,
               CONVERT(nvarchar(128), SERVERPROPERTY('ProductVersion')) AS version,
               CONVERT(int, SERVERPROPERTY('EngineEdition')) AS engine,
               HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'CONTROL') AS has_control,
               HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'ALTER') AS can_alter,
               HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'ALTER ANY DATABASE SCOPED CONFIGURATION') AS can_scope,
               is_auto_create_stats_on AS auto_create_statistics,
               is_auto_create_stats_incremental_on AS is_incremental,
               is_auto_update_stats_on AS auto_update_statistics,
               is_auto_update_stats_async_on AS auto_update_statistics_async,
               is_auto_shrink_on AS auto_shrink, is_auto_close_on AS auto_close,
               page_verify_option_desc AS page_verify,
               CONVERT(int, SERVERPROPERTY('IsFullTextInstalled')) AS fulltext_installed,
               CONVERT(int, SERVERPROPERTY('FilestreamEffectiveLevel')) AS filestream_level,
               HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'CREATE FULLTEXT CATALOG') AS can_create_catalog,
               compatibility_level, snapshot_isolation_state_desc AS snapshot_isolation,
               is_read_committed_snapshot_on AS read_committed_snapshot
        FROM sys.databases WHERE database_id = DB_ID() AND name = ?
        """,
        (name,),
    )["rows"]
    if len(rows) != 1 or rows[0]["name"] != name:
        raise Refusal("Cannot resolve exact database identity")
    db = rows[0]
    if (
        not db["host"]
        or db["host"].upper() != os.environ.get("COMPUTERNAME", "").upper()
        or not db["instance"]
        or db["instance"].upper() != instance_name.upper()
    ):
        raise Refusal("Cannot verify local SQL Server instance")
    if type(db["database_id"]) is not int or not 0 < db["database_id"] < 32767:
        raise Refusal("Cannot verify database ID")
    try:
        created = datetime.fromisoformat(db["created"])
        # The in-batch style 121 comparison must not discard identity bits.
        if (
            created.tzinfo is not None
            or created.microsecond % 1000
            or created.isoformat() != db["created"]
        ):
            raise ValueError
    except (ValueError, TypeError):
        raise Refusal("Cannot verify database creation time") from None
    if db["metadata_visible"] != 1:
        raise Refusal("Require VIEW DEFINITION and database ownership or VIEW ANY DATABASE")
    match = re.fullmatch(r"(1[4-7])\.0\.([1-9][0-9]{3})\.[0-9]+", db["version"] or "")
    if not match or db["engine"] not in (2, 3, 4):
        raise Refusal("Unsupported SQL Server build or engine edition")
    minimum = {14: (1000, 169), 15: (2000, 5), 16: (1000, 6), 17: (1000, 7)}
    if tuple(map(int, db["version"].split(".")[2:])) < minimum[int(match[1])]:
        raise Refusal("Pre-release SQL Server build")
    levels = list(range(100, int(match[1]) * 10 + 1, 10))
    if db["compatibility_level"] not in levels:
        raise Refusal("Cannot verify current compatibility level")
    properties = {
        key: db[key]
        for key in (
            "compatibility_level",
            "snapshot_isolation",
            "read_committed_snapshot",
            "page_verify",
            *_STATS,
        )
    }
    for key in _OFF_ONLY:
        if type(db[key]) not in (bool, int) or db[key] not in (0, 1):
            raise Refusal(f"Cannot verify {key.upper()} metadata")
        properties[key] = bool(db[key])
    properties["ledger"] = None
    if int(match[1]) >= 16:
        ledger = execute_query(
            conn, "SELECT is_ledger_on AS [ledger] FROM sys.databases WHERE database_id = DB_ID()"
        )["rows"]
        if len(ledger) != 1 or ledger[0]["ledger"] not in (0, 1):
            raise Refusal("Cannot verify ledger status")
        properties["ledger"] = bool(ledger[0]["ledger"])
    properties.update(_scoped(conn))
    properties["change_tracking"] = _tracking(conn)
    defaults = _defaults(conn, db, properties)
    return {**defaults, "database": db, "compatibility_levels": levels, "properties": properties}


def _switch(value):
    if type(value) is not bool:
        raise Refusal("Expected a boolean database option")
    return "ON" if value else "OFF"


def _statistics(db, prefix, desired):
    if not set(_STATS).intersection(desired):
        return {}
    if any(db[key] not in (0, 1) for key in _STATS):
        raise Refusal("Incomplete statistics metadata")
    if (
        "auto_create_statistics" in desired
        and desired["auto_create_statistics"] != db["auto_create_statistics"]
        and db["is_incremental"] != 0
    ):
        raise Refusal("Incremental statistics require a separate plan")
    update, async_ = _STATS[1:]
    if desired.get(async_, db[async_]) and not desired.get(update, db[update]):
        raise Refusal("Async statistics require automatic updates")
    keys = _STATS if desired.get(update, db[update]) else reversed(_STATS)
    return {
        key: f"{prefix} SET {key.upper()} {_switch(desired[key])}" for key in keys if key in desired
    }


def _optimizer(current, desired):
    statements = {}
    for key in _SCOPED:
        if key not in desired:
            continue
        if current["database"]["can_scope"] != 1 or key not in current["properties"]:
            raise Refusal("Missing scoped configuration or ALTER ANY DATABASE SCOPED CONFIGURATION")
        value = desired[key]
        if key == "maxdop":
            if type(value) is not int or not 0 <= value <= 32767:
                raise Refusal("Expected database maxdop from 0 to 32767")
        else:
            value = _switch(value)
        statements[key] = f"ALTER DATABASE SCOPED CONFIGURATION SET {key.upper()} = {value}"
    return statements


_UNITS = {1: "MINUTES", 2: "HOURS", 3: "DAYS"}
_MINUTES = {"MINUTES": 1, "HOURS": 60, "DAYS": 1440}


def _tracking(conn):
    rows = execute_query(
        conn,
        """
        SELECT is_auto_cleanup_on, retention_period, retention_period_units
        FROM sys.change_tracking_databases WHERE database_id = DB_ID()
        """,
    )["rows"]
    if not rows:
        return {"enabled": False}
    row = rows[0]
    if (
        len(rows) != 1
        or row["is_auto_cleanup_on"] not in (0, 1)
        or row["retention_period_units"] not in _UNITS
        or type(row["retention_period"]) is not int
        or row["retention_period"] < 1
    ):
        raise Refusal("Incomplete change tracking metadata")
    return {
        "enabled": True,
        "retention_period": row["retention_period"],
        "units": _UNITS[row["retention_period_units"]],
        "auto_cleanup": bool(row["is_auto_cleanup_on"]),
    }


def _tracking_sql(prefix, old, value):
    if (
        not isinstance(value, Mapping)
        or set(value) != {"enabled", "retention_period", "units", "auto_cleanup"}
        or value["enabled"] is not True
        or type(value["retention_period"]) is not int
        or not 1 <= value["retention_period"] <= 3650
        or value["units"] not in _MINUTES
    ):
        raise Refusal("Require enabled tracking, retention_period 1..3650, units and auto_cleanup")
    period, units = value["retention_period"], value["units"]
    cleanup = _switch(value["auto_cleanup"])
    enable = " = ON"
    if old["enabled"]:
        enable = ""
        if period * _MINUTES[units] < old["retention_period"] * _MINUTES[old["units"]] or (
            not old["auto_cleanup"] and value["auto_cleanup"]
        ):
            raise Refusal(
                "Cannot reduce retention or activate cleanup of existing tracking history"
            )
    return (
        f"{prefix} SET CHANGE_TRACKING{enable} "
        f"(CHANGE_RETENTION = {period} {units}, AUTO_CLEANUP = {cleanup})"
    )


_DEFAULTS = {
    "default_filegroup": "FG",
    "default_filestream_filegroup": "FD",
    "default_fulltext_catalog": "FT",
}


def _defaults(conn, db, properties):
    groups = execute_query(
        conn,
        """
        SELECT g.name, g.data_space_id, g.type, g.is_default, g.is_read_only,
               CASE WHEN EXISTS (SELECT 1 FROM sys.database_files f
                                  WHERE f.data_space_id = g.data_space_id)
                     AND NOT EXISTS (SELECT 1 FROM sys.database_files f
                                      WHERE f.data_space_id = g.data_space_id
                                        AND (f.state <> 0 OR f.is_read_only = 1 OR f.is_media_read_only = 1))
                    THEN 1 ELSE 0 END AS online
          FROM sys.filegroups g WHERE g.type IN ('FG', 'FD') ORDER BY g.data_space_id
        """,
    )["rows"]
    catalogs = []
    if db["fulltext_installed"] == 1:
        catalogs = execute_query(
            conn,
            """
            SELECT name, fulltext_catalog_id, is_default,
                   HAS_PERMS_BY_NAME(QUOTENAME(name), 'FULLTEXT CATALOG', 'ALTER') AS can_alter
              FROM sys.fulltext_catalogs ORDER BY fulltext_catalog_id
            """,
        )["rows"]
    for key, kind in _DEFAULTS.items():
        rows = catalogs if kind == "FT" else [g for g in groups if g["type"] == kind]
        active = [row["name"] for row in rows if row["is_default"] == 1]
        if (
            len(active) > 1
            or (kind == "FG" and not active)
            or any(row["is_default"] not in (0, 1) for row in rows)
        ):
            raise Refusal("Ambiguous database default metadata")
        properties[key] = active[0] if active else None
    return {"filegroups": groups, "fulltext_catalogs": catalogs}


def default_ids(current, desired):
    """Pin requested default objects independently of mutable default flags."""
    result = {}
    for key, kind in _DEFAULTS.items():
        if key not in desired:
            continue
        if kind == "FT":
            rows, field = current["fulltext_catalogs"], "fulltext_catalog_id"
        else:
            rows, field = current["filegroups"], "data_space_id"
        ids = [row[field] for row in rows if row["name"] == desired[key]]
        if len(ids) != 1 or type(ids[0]) is not int or ids[0] <= 0:
            raise Refusal("Cannot verify database default identity")
        result[key] = ids[0]
    return result


def _default_sql(current, prefix, key, name):
    quoted = ident(name)
    db = current["database"]
    kind = _DEFAULTS[key]
    if kind == "FT":
        matches = [row for row in current["fulltext_catalogs"] if row["name"] == name]
        if (
            db["fulltext_installed"] != 1
            or db["can_create_catalog"] != 1
            or len(matches) != 1
            or matches[0]["can_alter"] != 1
        ):
            raise Refusal(
                "Require installed full-text, existing catalog, ALTER and CREATE FULLTEXT CATALOG"
            )
        return f"ALTER FULLTEXT CATALOG {quoted} AS DEFAULT"
    if kind == "FD" and db["filestream_level"] not in (1, 2):
        raise Refusal("FILESTREAM access unavailable")
    matches = [row for row in current["filegroups"] if row["name"] == name and row["type"] == kind]
    if len(matches) != 1 or not valid_default_group(matches[0], kind, matches[0]["online"]):
        raise Refusal("Require an existing writable online filegroup of the requested type")
    return f"{prefix} MODIFY FILEGROUP {quoted} DEFAULT"


def validate(desired):
    """Reject malformed patches before connecting, including explicit nulls."""
    if (
        not isinstance(desired, Mapping)
        or not desired
        or set(desired)
        - {
            "compatibility_level",
            "page_verify",
            "change_tracking",
            *_OFF_ONLY,
            *_DEFAULTS,
            *_STATS,
            *_SCOPED,
        }
    ):
        raise Refusal("Expected a non-empty mapping of supported database options")
    for key, value in desired.items():
        if key in _DEFAULTS:
            ident(value)
        elif key == "change_tracking":
            _tracking_sql("", {"enabled": False}, value)
        elif key == "compatibility_level":
            if not valid_level(value):
                raise Refusal("Invalid compatibility level")
        elif key == "maxdop":
            if type(value) is not int or not 0 <= value <= 32767:
                raise Refusal("Expected database maxdop from 0 to 32767")
        elif key == "page_verify":
            if value != "CHECKSUM":
                raise Refusal("Only PAGE_VERIFY CHECKSUM is supported")
        elif key in _OFF_ONLY and value is not False:
            raise Refusal("Only OFF is supported")
        else:
            _switch(value)


def plan(current, desired):
    db = current["database"]
    if db["is_distributor"] != 0 or current["properties"]["ledger"]:
        raise Refusal("Distribution and ledger databases are not supported")
    if (
        db["database_id"] <= 4
        or db["state_desc"] != "ONLINE"
        or db["is_read_only"] != 0
        or db["source_database_id"] is not None
        or db["replica_id"] is not None
        or db["has_control"] != 1
        or db["can_alter"] != 1
    ):
        raise Refusal(
            "Require CONTROL and ALTER on an online writable user database outside availability groups"
        )
    validate(desired)
    statements = {}
    prefix = "ALTER DATABASE " + ident(db["name"])
    if "compatibility_level" in desired:
        value = desired["compatibility_level"]
        if not valid_level(value) or value not in current["compatibility_levels"]:
            raise Refusal("Unsupported compatibility_level for this build")
        statements["compatibility_level"] = f"{prefix} SET COMPATIBILITY_LEVEL = {value}"
    if "page_verify" in desired:
        if desired["page_verify"] != "CHECKSUM" or db["page_verify"] not in (
            "CHECKSUM",
            "TORN_PAGE_DETECTION",
            "NONE",
        ):
            raise Refusal("Only PAGE_VERIFY CHECKSUM is supported")
        statements["page_verify"] = f"{prefix} SET PAGE_VERIFY CHECKSUM"
    for key in _OFF_ONLY:
        if key in desired:
            if desired[key] is not False:
                raise Refusal(f"Only {key.upper()} OFF is supported")
            statements[key] = f"{prefix} SET {key.upper()} OFF"
    statements.update(_statistics(db, prefix, desired))
    statements.update(_optimizer(current, desired))
    properties = current["properties"]
    if "change_tracking" in desired:
        statements["change_tracking"] = _tracking_sql(
            prefix, properties["change_tracking"], desired["change_tracking"]
        )
    for key in _DEFAULTS:
        if key in desired:
            statements[key] = _default_sql(current, prefix, key, desired[key])
    return [
        (key, {"old": properties[key], "new": desired[key]}, sql)
        for key, sql in statements.items()
        if properties[key] != desired[key]
    ]


# The options connection is already in the target database. Exclude only its own
# activity; a session in another database can still hold locks in this one.
_READY = """
SELECT 1 AS ready FROM sys.databases AS d
 WHERE d.database_id = DB_ID()
   AND CONVERT(varbinary(256), d.name) = CONVERT(varbinary(256), CONVERT(nvarchar(128), ?))
   AND d.database_id = ? AND CONVERT(varchar(23), d.create_date, 121) = ?
   AND d.state = 0 AND d.is_read_only = 0 AND d.user_access = 0
   AND d.replica_id IS NULL AND d.group_database_id IS NULL
   AND HAS_PERMS_BY_NAME(NULL, NULL,
       CASE WHEN CONVERT(int, SERVERPROPERTY('ProductMajorVersion')) >= 16
            THEN 'VIEW SERVER PERFORMANCE STATE' ELSE 'VIEW SERVER STATE' END) = 1
   AND NOT EXISTS (SELECT 1 FROM sys.dm_exec_sessions
                    WHERE database_id = d.database_id AND is_user_process = 1 AND session_id <> @@SPID)
   AND NOT EXISTS (SELECT 1 FROM sys.dm_exec_requests
                    WHERE database_id = d.database_id AND session_id <> @@SPID)
   AND NOT EXISTS (SELECT 1 FROM sys.dm_tran_locks
                    WHERE resource_database_id = d.database_id AND request_session_id <> @@SPID)
"""


def require_idle(conn, db):
    created = datetime.fromisoformat(db["created"]).isoformat(sep=" ", timespec="milliseconds")
    params = (db["name"], db["database_id"], created)
    rows = execute_query(conn, _READY, params)["rows"]
    if len(rows) != 1 or type(rows[0]["ready"]) is not int or rows[0]["ready"] != 1:
        raise Refusal(
            "Require unchanged database identity, activity visibility and an idle database"
        )
    return params


def alter(conn, params, sql):
    batch = f"""IF NOT EXISTS ({_READY})
BEGIN
    THROW 50000, 'Database options preconditions changed', 1;
END;
{sql}"""
    with closing(conn.cursor()) as cursor:
        cursor.execute(batch, params)
        while cursor.nextset():
            pass


def projection(current):
    """Use the real planner on the same snapshot, including permissions and dependencies."""
    properties, omitted = {}, {}
    for key, value in current["properties"].items():
        if key in ("ledger", "read_committed_snapshot", "snapshot_isolation"):
            omitted[key] = "read_only"
            continue
        if value is None:
            omitted[key] = "unset"
            continue
        candidate = {**properties, key: value}
        try:
            if plan(current, candidate):
                omitted[key] = "would_change"
                continue
            default_ids(current, candidate)
        except Refusal as exc:
            omitted[key] = str(exc)
        else:
            properties = candidate
    return {"settings": properties, "omitted": omitted}
