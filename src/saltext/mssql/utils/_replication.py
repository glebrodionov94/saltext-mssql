"""Read local distribution metadata and plan ordered, dependency-checked changes."""

import datetime
import ntpath
import os
import re

from saltext.mssql.utils._odbc import ODBCError
from saltext.mssql.utils._sql import execute_query, quote_identifier


def validate(database, working_directory, ensure, allow_drop):
    if not isinstance(database, str) or not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_$-]{0,127}", database):
        raise ValueError("Specify a simple distribution database name")
    if database.lower() in ("master", "model", "msdb", "tempdb"):
        raise ValueError("A system database cannot be used for distribution")
    if ensure == "absent":
        if allow_drop is not True:
            raise ValueError("Removing the Distributor and its database requires allow_drop=True")
        return None
    if ensure != "present":
        raise ValueError("ensure must be present or absent")
    path = working_directory.replace("/", "\\") if isinstance(working_directory, str) else None
    if (not isinstance(path, str) or len(path.encode("utf-16-le")) > 510
            or not re.fullmatch(r"[a-zA-Z]:\\[^:*?<>|\"/\x00-\x1f]+", path)
            or any(part.endswith((" ", ".")) for part in path.split("\\"))):
        raise ValueError("Specify an absolute local snapshot directory of up to 255 characters")
    if not os.path.isdir(path):
        raise ValueError("Create the snapshot directory and assign agent permissions first")
    return ntpath.normpath(path)


def _rows(conn, query, *params):
    rows = execute_query(conn, query, params)["rows"]
    return [{key.lower(): value for key, value in row.items()} for row in rows]


def _one(conn, query):
    rows = _rows(conn, query)
    if len(rows) != 1:
        raise RuntimeError("Unable to determine local replication status")
    return rows[0]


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
        raise ValueError("Requires a distribution-capable SQL Server 2012 or later edition")
    if caps["is_admin"] != 1:
        raise PermissionError("Replication configuration requires sysadmin")
    if not caps["server_name"] or caps["server_name"].casefold() != (caps["registered"] or "").casefold():
        raise ValueError("Correct the local SQL Server registration before configuring replication")
    feature = _one(conn, """
        SET NOCOUNT ON;
        DECLARE @installed int;
        EXEC @installed = sys.sp_MS_replication_installed;
        SELECT @installed AS installed;
    """)
    if feature["installed"] != 1:
        raise ValueError("SQL Server Replication components are not installed")
    return caps["server_name"]


def snapshot(conn, server, database):
    status = _one(conn, "EXEC sys.sp_get_distributor")
    installed = status["installed"]
    distributor = status["distribution server"]
    if installed not in (0, 1) or (installed and not distributor):
        raise RuntimeError("Incomplete distributor metadata")
    if distributor and distributor.casefold() != server.casefold():
        raise ValueError("A remote Distributor is outside the local management scope")
    dbs = _rows(conn, """
        SELECT name, is_distributor, state_desc, is_published, is_merge_published, is_subscribed,
               CASE WHEN name = ? THEN 1 ELSE 0 END AS target,
               source_database_id, database_id
        FROM sys.databases
        WHERE is_distributor = 1 OR name = ? OR is_published = 1 OR is_merge_published = 1
              OR is_subscribed = 1 OR source_database_id IS NOT NULL
    """, database, database)
    databases = [d for d in dbs if d["is_distributor"]]
    if len(databases) > 1:
        raise ValueError("Only a dedicated local distribution database is supported")
    db = databases[0] if databases else None
    if bool(status["distribution db installed"]) != bool(db):
        raise ValueError("Inconsistent distribution database metadata")
    if db and (not installed or db["state_desc"] != "ONLINE"):
        raise ValueError("Distribution database is offline or detached from its Distributor")
    publishers = _rows(conn, "EXEC sys.sp_helpdistpublisher") if db else []
    # sp_helpdistpublisher can return credentials. Expose only selected properties.
    local = [row for row in publishers if row["name"].casefold() == server.casefold()]
    if len(local) > 1:
        raise ValueError("Ambiguous Publisher metadata")
    publisher = local[0] if local else None
    if publisher and publisher["distribution_db"].casefold() != db["name"].casefold():
        raise ValueError("Publisher and distribution database disagree")
    return {
        "server": server, "distributor": bool(installed),
        "database": db["name"] if db else None,
        "database_collision": any(not row["is_distributor"] and row["target"] for row in dbs),
        "publisher": bool(publisher),
        "working_directory": publisher["working_directory"] if publisher else None,
        "trusted": publisher["security_mode"] == 1 if publisher else None,
        "shared": bool(status["has remote distribution publisher"] or len(publishers) > len(local)),
        "in_use": any(row["is_published"] or row["is_merge_published"] or row["is_subscribed"]
                      or (db and row["source_database_id"] == db["database_id"]) for row in dbs),
    }


def plan(current, database, path, ensure):
    server = current["server"]
    db = current["database"]
    if current["shared"]:
        raise ValueError("Refusing to modify a shared Distributor")
    if db and db != database:
        raise ValueError("A different distribution database is configured. Specify its exact name")
    if current["publisher"] and not current["trusted"]:
        raise ValueError("Only Windows-authenticated Publishers are managed")
    steps = []
    if ensure == "absent":
        if current["in_use"]:
            raise ValueError("Remove publications, subscriptions and distribution snapshots first")
        if current["publisher"]:
            steps.append(("dropdistpublisher", {"publisher": server, "no_checks": 0}))
        if db:
            steps.append(("dropdistributiondb", {"database": db}))
        if current["distributor"]:
            steps.append(("dropdistributor", {"no_checks": 0}))
        return steps
    if current["database_collision"]:
        raise ValueError("Refusing to convert an existing user database into a distribution database")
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


def report(conn):
    stamp = _one(conn, "SELECT SYSUTCDATETIME() AS observed_at_utc, "
                 "IS_SRVROLEMEMBER('sysadmin') AS is_admin")
    issues = []
    result = dict(result=True, observed_at_utc=stamp["observed_at_utc"], issues=issues,
                  distributors=[], databases=[], publishers=[], publications=[],
                  subscriptions=[], agents=[])

    def read(section, sql, database=None):
        def issue(reason):
            issues.append(dict(section=section, database=database, reason=reason))

        try:
            rows = _rows(conn, sql)
        except Exception as exc:
            category = exc.classification if isinstance(exc, ODBCError) else None
            if section == "components" and category == "replication_not_installed":
                return [{"installed": 0}]
            denied = isinstance(exc, PermissionError) or category == "permission_denied"
            issue("permission_denied" if denied else "unavailable")
            return []
        if len(rows) > 100:
            issue("truncated")
        if section in ("components", "distributor"):
            if len(rows) != 1 or rows[0].get("installed") not in (0, 1):
                issue("unavailable")
                return []
        return rows[:100]

    status = read("distributor", "EXEC sys.sp_get_distributor")
    if status and status[0]["distribution server"]:
        result["distributors"].append(status[0]["distribution server"])
    components = read("components", "SET NOCOUNT ON; DECLARE @i int; "
                      "EXEC @i=sys.sp_MS_replication_installed; SELECT @i AS installed")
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
                sampled = row.pop("sampled_at", None)
                age = row.get("age_seconds")
                if sampled and row.get("event_time"):
                    age = (datetime.datetime.fromisoformat(sampled)
                           - datetime.datetime.fromisoformat(row["event_time"])).total_seconds()
                row["age_seconds"] = age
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
