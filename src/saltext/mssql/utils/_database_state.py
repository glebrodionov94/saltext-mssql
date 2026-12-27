"""Private guards for local database state changes from master."""

import os
from contextlib import closing

from saltext.mssql.utils._connection import _local_server
from saltext.mssql.utils._sql import execute_query
from saltext.mssql.utils._sql import quote_identifier


class Refusal(ValueError):
    """Fixed, operator-safe refusal (not a driver diagnostic)."""


def validate(name, desired, instance_name, allow_offline, confirm, test):
    if any(type(flag) is not bool for flag in (allow_offline, confirm, test)):
        raise Refusal("allow_offline, confirm and test must be literal booleans")
    if not (test or confirm):
        raise Refusal("Use test=True for preview or confirm=True to apply")
    if desired not in ("ONLINE", "OFFLINE"):
        raise Refusal("desired must be ONLINE or OFFLINE")
    if desired == "OFFLINE" and not allow_offline:
        raise Refusal("OFFLINE requires allow_offline=True")
    if (not isinstance(name, str) or not name or name.strip() != name
            or any(ord(c) < 32 for c in name) or len(name.encode("utf-16le")) > 256):
        raise Refusal("Invalid database identifier")
    if name.lower() in ("master", "tempdb", "model", "msdb", "mssqlsystemresource"):
        raise Refusal("System databases are protected")
    _local_server(instance_name)


# sys.databases.is_subscribed always reports zero. The compatibility view
# includes snapshot, transactional and merge subscription bits in category.
# Mirroring metadata can disappear offline; exclude even idle endpoints.
_INSPECT = """
SELECT d.name, d.database_id, CONVERT(varchar(23), d.create_date, 121) AS created,
       d.state_desc, HAS_DBACCESS(d.name) AS accessible,
       CONVERT(nvarchar(128), SERVERPROPERTY('ComputerNamePhysicalNetBIOS')) AS host,
       COALESCE(CONVERT(nvarchar(128), SERVERPROPERTY('InstanceName')), N'MSSQLSERVER') AS instance,
       CONVERT(int, SERVERPROPERTY('ProductMajorVersion')) AS major,
       CONVERT(int, SERVERPROPERTY('EngineEdition')) AS engine,
       IS_SRVROLEMEMBER('sysadmin') AS is_admin,
       CASE WHEN CONVERT(int, SERVERPROPERTY('IsHadrEnabled')) = 0
              AND CONVERT(int, SERVERPROPERTY('IsClustered')) = 0
              AND d.replica_id IS NULL AND d.group_database_id IS NULL
              AND NOT EXISTS (SELECT 1 FROM sys.database_mirroring_endpoints)
              AND NOT EXISTS (SELECT 1 FROM sys.database_mirroring m
                              WHERE m.database_id = d.database_id AND m.mirroring_guid IS NOT NULL)
              AND NOT EXISTS (SELECT 1 FROM msdb.dbo.log_shipping_primary_databases
                              WHERE primary_database COLLATE DATABASE_DEFAULT = d.name)
              AND NOT EXISTS (SELECT 1 FROM msdb.dbo.log_shipping_secondary_databases
                              WHERE secondary_database COLLATE DATABASE_DEFAULT = d.name)
              AND d.is_published = 0 AND d.is_merge_published = 0 AND d.is_distributor = 0
              AND EXISTS (SELECT 1 FROM sys.sysdatabases s
                          WHERE s.dbid = d.database_id AND s.category = 0)
              AND d.is_cdc_enabled = 0 AND d.source_database_id IS NULL
              AND NOT EXISTS (SELECT 1 FROM sys.databases s WHERE s.source_database_id = d.database_id)
              AND d.is_read_only = 0 AND d.is_in_standby = 0 AND d.user_access = 0
              AND d.is_auto_close_on = 0
            THEN 1 ELSE 0 END AS eligible,
       CASE WHEN EXISTS (SELECT 1 FROM sys.dm_exec_sessions
                         WHERE database_id = d.database_id AND is_user_process = 1)
              OR EXISTS (SELECT 1 FROM sys.dm_exec_requests
                         WHERE database_id = d.database_id AND session_id <> @@SPID)
              OR EXISTS (SELECT 1 FROM sys.dm_tran_locks
                         WHERE resource_database_id = d.database_id AND request_session_id <> @@SPID)
            THEN 1 ELSE 0 END AS busy
FROM sys.databases AS d
WHERE d.name = ?
"""


def snapshot(conn, name, instance_name):
    rows = execute_query(conn, _INSPECT, (name,))["rows"]
    if len(rows) != 1 or rows[0]["name"] != name:
        raise Refusal("Cannot resolve exact database identity")
    row = rows[0]
    if (not row["host"] or row["host"].upper() != os.environ.get("COMPUTERNAME", "").upper()
            or row["instance"].upper() != instance_name.upper()):
        raise Refusal("Cannot verify local SQL Server instance")
    if row["major"] not in (14, 15, 16, 17) or row["engine"] not in (2, 3):
        raise Refusal("Requires SQL Server 2017-2025 EngineEdition 2 or 3")
    if row["is_admin"] != 1:
        raise Refusal("Database state management requires sysadmin")
    if (not 4 < row["database_id"] < 32767 or not row["created"] or row["eligible"] != 1
            or row["state_desc"] not in ("ONLINE", "OFFLINE")):
        raise Refusal("Requires an ordinary standalone ONLINE or OFFLINE user database")
    if row["state_desc"] == "ONLINE" and row["accessible"] != 1:
        raise Refusal("Database is not accessible after recovery")
    return row


def transition(conn, before, desired):
    """Recheck the plan in the DDL batch. NO_WAIT protects late arrivals."""
    target = {"ONLINE": "ONLINE", "OFFLINE": "OFFLINE"}[desired]
    statement = f"""
        IF NOT EXISTS (
            SELECT 1 FROM ({_INSPECT}) AS checked
            WHERE database_id = ? AND created = ? AND state_desc = ?
              AND eligible = 1 AND busy = 0 AND is_admin = 1
              AND (state_desc = 'OFFLINE' OR accessible = 1)
        )
        BEGIN
            THROW 50000, 'Database state preconditions changed', 1;
        END;
        ALTER DATABASE {quote_identifier(before['name'])} SET {target} WITH NO_WAIT;
    """
    params = (before["name"], before["database_id"], before["created"], before["state_desc"])
    with closing(conn.cursor()) as cursor:
        cursor.execute(statement, params)
        while cursor.nextset():
            pass
