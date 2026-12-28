"""Read local distribution metadata and plan ordered, dependency-checked changes."""

import ctypes
import datetime
import ntpath
import os
import re
import stat
from pathlib import PureWindowsPath

from saltext.mssql.utils._odbc import ODBCError
from saltext.mssql.utils._sql import execute_query, quote_identifier


class ReplicationError(ValueError):
    """A replication guard failure with a safe operator-facing message."""


def _attributes(path):
    return os.lstat(path).st_file_attributes


def validate(database, working_directory, ensure, allow_drop):
    if not isinstance(database, str) or not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_$-]{0,127}", database):
        raise ReplicationError("Specify a simple distribution database name")
    if database.lower() in ("master", "model", "msdb", "tempdb"):
        raise ReplicationError("A system database cannot be used for distribution")
    if ensure == "absent":
        if allow_drop is not True:
            raise ReplicationError("Removing the Distributor and its database requires allow_drop=True")
        return None
    if ensure != "present":
        raise ReplicationError("ensure must be present or absent")
    path = working_directory.replace("/", "\\") if isinstance(working_directory, str) else None
    if (not isinstance(path, str) or len(path.encode("utf-16-le")) > 510
            or not re.fullmatch(r"[a-zA-Z]:\\[^:*?<>|\"/\x00-\x1f]+", path)
            or any(part.endswith((" ", ".")) for part in path.split("\\"))):
        raise ReplicationError("Specify an absolute local snapshot directory of up to 255 characters")
    target = PureWindowsPath(path)
    if len(target.parts) < 2 or any(
        re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]",
                     part.split(".")[0].rstrip(), flags=re.I) for part in target.parts[1:]
    ):
        raise ReplicationError("Specify a non-root snapshot directory without device names")
    if ctypes.windll.kernel32.GetDriveTypeW(target.anchor) != 3:
        raise ReplicationError("Snapshot directory must be on a fixed local drive")
    current = target.anchor
    for part in target.parts[1:]:
        current = ntpath.join(current, part)
        try:
            attributes = _attributes(current)
        except OSError:
            raise ReplicationError("Cannot verify the local snapshot directory") from None
        if (not attributes & stat.FILE_ATTRIBUTE_DIRECTORY
                or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ReplicationError("Snapshot directory must not traverse a reparse point")
    return ntpath.normpath(path)


def _rows(conn, query, *params, required=()):
    data = execute_query(conn, query, params)
    columns = data.get("columns") or []
    names = {key.lower() for key in columns}
    if (not columns or len(names) != len(columns) or not set(required).issubset(names)
            or any(set(row) != set(columns) for row in data["rows"])):
        raise ReplicationError("Incomplete replication result set")
    # Report queries have a fixed projection. Never return unexpected columns.
    return [{key.lower(): value for key, value in row.items()
             if not required or key.lower() in required} for row in data["rows"]]


def _one(conn, query):
    rows = _rows(conn, query)
    if len(rows) != 1:
        raise ReplicationError("Unable to determine local replication status")
    return rows[0]


_COMPONENT_PROBE = """
    SET NOCOUNT ON;
    DECLARE @installed int;
    EXEC @installed = sys.sp_MS_replication_installed;
    SELECT @installed AS installed;
"""


class DiagnosticError(ReplicationError):
    """A fixed operational category and a safe message, never provider text."""

    def __init__(self, status, message):
        super().__init__(f"{status}: {message}")
        self.status = status


def _component_error(status):
    messages = {
        "missing_components": "SQL Server Replication components are not installed",
        "permission_denied": "Permission denied checking SQL Server Replication components",
        "unavailable": "Cannot verify SQL Server Replication components",
    }
    return DiagnosticError(status, messages[status])


def failure_status(exc, *, components=False):
    category = exc.classification if isinstance(exc, ODBCError) else None
    if components and category == "replication_not_installed":
        return "missing_components"
    if isinstance(exc, PermissionError) or category == "permission_denied":
        return "permission_denied"
    return "unavailable"


def check(conn):
    caps = _one(conn, """
        SELECT CAST(SERVERPROPERTY('ProductMajorVersion') AS int) AS major,
               CAST(SERVERPROPERTY('EngineEdition') AS int) AS engine,
               CAST(SERVERPROPERTY('Edition') AS nvarchar(128)) AS edition,
               CAST(SERVERPROPERTY('ServerName') AS nvarchar(256)) AS server_name,
               @@SERVERNAME AS registered, IS_SRVROLEMEMBER('sysadmin') AS is_admin
    """)
    if ((caps["major"] or 0) < 11 or caps["engine"] not in (2, 3)
            or "web" in (caps["edition"] or "").lower()):
        raise ReplicationError("Requires a distribution-capable SQL Server 2012 or later edition")
    if caps["is_admin"] != 1:
        status = "permission_denied" if caps["is_admin"] == 0 else "unavailable"
        raise DiagnosticError(status, "Replication configuration requires sysadmin")
    if not caps["server_name"] or caps["server_name"].casefold() != (caps["registered"] or "").casefold():
        raise ReplicationError("Correct the local SQL Server registration before configuring replication")
    try:
        feature = _one(conn, _COMPONENT_PROBE)
    except Exception as exc:
        raise _component_error(failure_status(exc, components=True)) from None
    if feature.get("installed") == 0:
        raise _component_error("missing_components")
    if feature.get("installed") != 1:
        raise _component_error("unavailable")
    return caps["server_name"]


# Replication uses an RPC link even for a local Distributor. Inspect catalog
# fields in SQL; never return provider strings or use a linked server as a target.
_LINK_CHECK = """
    SELECT SYSUTCDATETIME() AS observed_at_utc, IS_SRVROLEMEMBER('sysadmin') AS is_admin,
           @@SERVERNAME AS server_name,
           CASE WHEN EXISTS (
               SELECT 1 FROM sys.servers
               WHERE server_id <> 0
                 AND (is_distributor = 1 OR name COLLATE Latin1_General_100_CI_AS = N'repl_distributor')
                 AND (data_source IS NULL OR @@SERVERNAME IS NULL
                      OR UPPER(data_source) COLLATE Latin1_General_100_BIN2 <>
                         UPPER(@@SERVERNAME) COLLATE Latin1_General_100_BIN2
                      OR DATALENGTH(data_source) <> DATALENGTH(@@SERVERNAME)
                      OR NULLIF(provider_string, N'') IS NOT NULL
                      OR provider IS NULL OR provider NOT IN
                         (N'SQLNCLI', N'SQLNCLI11', N'MSOLEDBSQL', N'MSOLEDBSQL19'))
           ) THEN 1 ELSE 0 END AS unsafe_link
"""


# Repeat at the write boundary after catalog reads and filesystem checks.
WRITE_GUARD = f"""
    IF NOT EXISTS (
        SELECT 1 FROM ({_LINK_CHECK}) AS link
        WHERE link.is_admin = 1 AND link.unsafe_link = 0
          AND link.server_name = CONVERT(nvarchar(256), SERVERPROPERTY('ServerName'))
    ) THROW 50000, 'Cannot verify local Distributor link', 1;
"""


def snapshot(conn, server, database):
    link = _one(conn, _LINK_CHECK)
    if (link["is_admin"] != 1 or link["unsafe_link"] != 0
            or link["server_name"].casefold() != server.casefold()):
        raise ReplicationError("Refusing a remote or unverifiable Distributor link")
    status = _one(conn, "EXEC sys.sp_get_distributor")
    installed = status["installed"]
    distributor = status["distribution server"]
    if (installed not in (0, 1) or bool(installed) != bool(distributor)
            or status["distribution db installed"] not in (0, 1)
            or status["has remote distribution publisher"] not in (0, 1)):
        raise ReplicationError("Incomplete distributor metadata")
    if distributor and distributor.casefold() != server.casefold():
        raise ReplicationError("A remote Distributor is outside the local management scope")
    dbs = _rows(conn, """
        SELECT name, is_distributor, state_desc, is_published, is_merge_published,
               CASE WHEN name = ? THEN 1 ELSE 0 END AS target,
               source_database_id, database_id, create_date
        FROM sys.databases
        WHERE is_distributor = 1 OR name = ? OR is_published = 1 OR is_merge_published = 1
              OR source_database_id IS NOT NULL
    """, database, database, required=("name", "is_distributor", "state_desc", "is_published",
                                      "is_merge_published", "target", "source_database_id",
                                      "database_id", "create_date"))
    if any(row[key] not in (0, 1) for row in dbs for key in (
            "is_distributor", "is_published", "is_merge_published", "target")):
        raise ReplicationError("Incomplete database flags")
    databases = [d for d in dbs if d["is_distributor"]]
    if len(databases) > 1:
        raise ReplicationError("Only a dedicated local distribution database is supported")
    db = databases[0] if databases else None
    if bool(status["distribution db installed"]) != bool(db):
        raise ReplicationError("Inconsistent distribution database metadata")
    if db and (not db["database_id"] or not db["create_date"]):
        raise ReplicationError("Missing distribution database identity")
    if db and (not installed or db["state_desc"] != "ONLINE"):
        raise ReplicationError("Distribution database is offline or detached from its Distributor")
    # sys.databases.is_subscribed is always zero, even on a Subscriber.
    dependencies = 0
    if db:
        quoted = quote_identifier(db["name"])
        dependencies = _one(conn, f"""
            SELECT CASE WHEN EXISTS (SELECT 1 FROM {quoted}.dbo.MSpublications)
                          OR EXISTS (SELECT 1 FROM {quoted}.dbo.MSsubscriptions)
                          OR EXISTS (SELECT 1 FROM {quoted}.dbo.MSmerge_subscriptions)
                        THEN 1 ELSE 0 END AS dependencies
        """)["dependencies"]
        if dependencies not in (0, 1):
            raise ReplicationError("Unable to verify distribution dependencies")
    # sp_helpdistpublisher also returns credentials to sysadmins.
    publishers = _rows(conn, """
        SELECT name, distribution_db, security_mode, working_directory,
               publisher_type, third_party FROM msdb.dbo.MSdistpublishers ORDER BY name
    """, required=("name", "distribution_db", "security_mode", "working_directory",
                   "publisher_type", "third_party")) if db else []
    local = [row for row in publishers if row["name"].casefold() == server.casefold()]
    if len(local) > 1:
        raise ReplicationError("Ambiguous Publisher metadata")
    publisher = local[0] if local else None
    if publisher and (publisher["third_party"] != 0 or publisher["publisher_type"] != "MSSQLSERVER"):
        raise ReplicationError("Only the local SQL Server Publisher is supported")
    if publisher and publisher["distribution_db"] != db["name"]:
        raise ReplicationError("Publisher and distribution database disagree")
    return {
        "server": server, "distributor": bool(installed),
        "database": db["name"] if db else None,
        "database_id": db["database_id"] if db else None,
        "database_created": db["create_date"] if db else None,
        "database_collision": any(not row["is_distributor"] and row["target"] for row in dbs),
        "publisher": bool(publisher),
        "working_directory": publisher["working_directory"] if publisher else None,
        "trusted": publisher["security_mode"] == 1 if publisher else None,
        "shared": bool(status["has remote distribution publisher"] or len(publishers) > len(local)),
        "in_use": bool(dependencies) or any(
            row["is_published"] or row["is_merge_published"]
            or (db and row["source_database_id"] == db["database_id"]) for row in dbs
        ),
    }


def plan(current, database, path, ensure):
    server = current["server"]
    db = current["database"]
    if current["shared"]:
        raise ReplicationError("Refusing to modify a shared Distributor")
    if db and db != database:
        raise ReplicationError("A different distribution database is configured. Specify its exact name")
    if current["publisher"] and not current["trusted"]:
        raise ReplicationError("Only Windows-authenticated Publishers are managed")
    steps = []
    if ensure == "absent":
        if current["in_use"]:
            raise ReplicationError("Remove publications, subscriptions and distribution snapshots first")
        if current["publisher"]:
            steps.append(("dropdistpublisher", {"publisher": server, "no_checks": 0}))
        if db:
            steps.append(("dropdistributiondb", {"database": db}))
        if current["distributor"]:
            steps.append(("dropdistributor", {"no_checks": 0}))
        return steps
    if current["database_collision"]:
        raise ReplicationError("Refusing to convert an existing user database into a distribution database")
    if not current["distributor"]:
        steps.append(("adddistributor", {"distributor": server}))
    if not db:
        steps.append(("adddistributiondb", {"database": database, "security_mode": 1}))
    if not current["publisher"]:
        steps.append(("adddistpublisher", {"publisher": server, "distribution_db": database,
                                           "security_mode": 1, "working_directory": path}))
    elif ntpath.normcase(ntpath.normpath(current["working_directory"] or "")) != ntpath.normcase(path):
        steps.append(("changedistpublisher", {"publisher": server, "property": "working_directory",
                                              "value": path}))
    return steps


def _agent_sql(db, kind):
    merge = kind == "merge"
    history = "MSmerge_sessions" if merge else f"MS{kind}_history"
    observed = "COALESCE(end_time, start_time)" if merge else "[time]"
    order = "start_time DESC, session_id" if merge else "[time] DESC, [timestamp]"
    latency = {
        "distribution": "current_delivery_latency",
        "logreader": "delivery_latency",
    }.get(kind, "NULL")
    return f"""
        SELECT TOP (101) a.id, a.name, a.publisher_id, a.publisher_db, a.publication,
               h.runstatus, h.event_time, h.lag_ms,
               GETDATE() AS sampled_at
        FROM {db}.dbo.MS{kind}_agents AS a
        OUTER APPLY (
            SELECT TOP (1) runstatus, {observed} AS event_time, {latency} AS lag_ms
            FROM {db}.dbo.{history} WHERE agent_id=a.id ORDER BY {order} DESC
        ) AS h ORDER BY a.id
    """


_REPORT_COLUMNS = {
    "components": ("installed",),
    "distributor": ("installed", "distribution server"),
    "databases": ("name", "is_distributor", "is_published", "is_merge_published", "is_subscribed"),
    "publishers": ("name", "distribution_db"),
    "publications": ("publisher_id", "publisher_db", "publication_id", "publication", "publication_type"),
    "subscriptions": ("publisher_id", "publisher_db", "publication_id", "subscriber_id",
                      "subscriber_db", "subscription_type", "status", "agent_id"),
}
_AGENT_COLUMNS = ("id", "name", "publisher_id", "publisher_db", "publication", "runstatus",
                  "event_time", "lag_ms", "sampled_at")


def _local_time(value):
    # SQL datetime from _sql.json_safe, never a date-only value or UTC instant.
    if not isinstance(value, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?", value):
        raise ReplicationError("Invalid local history timestamp")
    return datetime.datetime.fromisoformat(value)


def _history(row):
    sample = _local_time(row["sampled_at"])
    event = row["event_time"]
    age = None if event is None else (sample - _local_time(event)).total_seconds()
    status = row["runstatus"]
    if status is not None and type(status) is not int:
        raise ReplicationError("Invalid agent run status")
    return {**{k: v for k, v in row.items() if k != "sampled_at"}, "age_seconds": age}


def report(conn):
    stamp = _one(conn, _LINK_CHECK)
    issues = []
    result = dict(result=True, observed_at_utc=stamp["observed_at_utc"], issues=issues,
                  distributors=[], databases=[], publishers=[], publications=[],
                  subscriptions=[], agents=[])

    def read(section, sql, database=None):
        def issue(reason):
            issues.append(dict(section=section, database=database, reason=reason))

        try:
            rows = _rows(conn, sql, required=_REPORT_COLUMNS.get(section, _AGENT_COLUMNS))
            if section not in _REPORT_COLUMNS:
                rows = [_history(row) for row in rows]
            if section == "databases":
                for row in rows:
                    if row["is_distributor"] not in (0, 1):
                        raise ReplicationError("Invalid Distributor flag")
                    if row["is_distributor"]:
                        quote_identifier(row["name"])
        except Exception as exc:
            reason = failure_status(exc, components=section == "components")
            if reason == "missing_components":
                return [{"installed": 0}]
            issue(reason)
            return []
        if len(rows) > 100:
            issue("truncated")
        if section in ("components", "distributor"):
            if len(rows) != 1 or rows[0].get("installed") not in (0, 1):
                issue("unavailable")
                return []
        if section == "distributor":
            server = rows[0].get("distribution server")
            if rows[0]["installed"]:
                if not isinstance(server, str) or not server.strip():
                    issue("unavailable")
                    return []
            elif server not in (None, ""):
                issue("unavailable")
                return []
        return rows[:100]

    if stamp["is_admin"] == 1 and stamp["unsafe_link"] == 0:
        status = read("distributor", "EXEC sys.sp_get_distributor")
    else:
        status = []
        issues.append(dict(section="distributor", database=None, reason="unavailable"))
    if status and status[0]["installed"]:
        result["distributors"].append(status[0]["distribution server"])
    components = read("components", _COMPONENT_PROBE)
    databases = read("databases", """
        SELECT TOP (101) name, is_distributor, is_published, is_merge_published,
               CAST(NULL AS bit) AS is_subscribed
        FROM sys.databases WHERE is_distributor=1 OR is_published=1 OR is_merge_published=1
        ORDER BY database_id
    """)
    result["databases"] = databases
    if stamp["is_admin"] != 1:
        issues.append(dict(section="visibility", database=None, reason="limited_permissions"))
    local = [row["name"] for row in databases if row["is_distributor"]]
    if local:
        result["publishers"] = read("publishers", """
            SELECT TOP (101) name, distribution_db FROM msdb.dbo.MSdistpublishers ORDER BY name
        """)
    outcomes = {1: "started", 2: "succeeded", 3: "in_progress", 4: "idle", 5: "retry", 6: "failed"}
    for name in local[:4]:
        db = quote_identifier(name)
        for section, sql in (
            ("publications", f"""
                SELECT TOP (101) publisher_id, publisher_db, publication_id, publication,
                       publication_type FROM {db}.dbo.MSpublications
                ORDER BY publisher_id, publisher_db, publication_id
            """),
            ("subscriptions", f"""
                SELECT DISTINCT TOP (101) publisher_id, publisher_db, publication_id,
                       subscriber_id, subscriber_db, subscription_type, status, agent_id
                FROM {db}.dbo.MSsubscriptions ORDER BY 1,2,3,4,5,6,7,8
            """),
        ):
            result[section].extend(dict(row, distribution_db=name) for row in read(section, sql, name))
        for kind in ("distribution", "logreader", "snapshot", "merge"):
            for row in read(kind, _agent_sql(db, kind), name):
                # DATEDIFF(second) counts boundaries and can overflow on old history.
                age = row["age_seconds"]
                result["agents"].append(dict(
                    row, kind=kind, distribution_db=name,
                    outcome=outcomes.get(row["runstatus"], "unknown"),
                    stale=None if age is None or age < 0 else age > 900,
                ))
    if len(local) > 4:
        issues.append(dict(section="distribution_databases", database=None, reason="truncated"))
    configured = databases or (status and status[0]["installed"]) or result["distributors"]
    result["status"] = "configured" if configured else "unconfigured"
    if issues:
        result["status"] = "partial"
    elif components[0]["installed"] == 0:
        result["status"] = "missing_components"
    return result
