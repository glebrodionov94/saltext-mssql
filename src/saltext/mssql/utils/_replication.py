"""Read local distribution metadata and plan ordered, dependency-checked changes."""

import ntpath
import os
import re

from saltext.mssql.utils._sql import execute_query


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
