"""Private validation, planning and verification for new native disk media."""

import hashlib
import json
import os
import re
from datetime import datetime
from datetime import timedelta
from pathlib import Path

from saltext.mssql.utils import _storage
from saltext.mssql.utils._restore import Refusal
from saltext.mssql.utils._restore import _guid
from saltext.mssql.utils._restore import _literal
from saltext.mssql.utils._restore import _name
from saltext.mssql.utils._restore import _path
from saltext.mssql.utils._restore import _query
from saltext.mssql.utils._restore import require
from saltext.mssql.utils._sql import quote_identifier


def inputs(name, destination, description, retention_days, instance, timeout):
    require(
        isinstance(instance, str) and re.fullmatch(r"[A-Za-z0-9_$#]{1,16}", instance),
        "Invalid local instance",
    )
    require(type(timeout) is int and 1 <= timeout <= 86400, "Invalid statement timeout")
    require(
        _name(name) and name.casefold() not in {"master", "msdb", "model", "tempdb"},
        "Expected a user database",
    )
    require(
        isinstance(description, str)
        and description
        and description.isprintable()
        and description == description.strip()
        and len(description.encode("utf-16le")) <= 510,
        "Expected a printable description of 1 to 255 UTF-16 units",
    )
    require(
        type(retention_days) is int and 1 <= retention_days <= 3650,
        "Expected 1 to 3650 retention days",
    )
    path = _path(destination)
    require(path.lower().endswith(".bak"), "Expected a new local .bak path")
    return dict(
        instance_name=instance,
        database=name,
        destination=path,
        description=description,
        retention_days=retention_days,
        timeout=timeout,
        backup_type="full",
        copy_only=True,
        checksum=True,
        new_media=True,
    )


def preflight(conn, plan):
    (db,) = _query(
        conn,
        """
        SELECT CONVERT(int, SERVERPROPERTY('ProductMajorVersion')) AS major,
               CONVERT(int, SERVERPROPERTY('EngineEdition')) AS engine,
               IS_SRVROLEMEMBER('sysadmin') AS admin,
               d.name, d.database_id, d.state_desc, d.replica_id, d.source_database_id,
               CONVERT(nvarchar(36), r.database_guid) AS database_guid
          FROM sys.databases AS d JOIN sys.database_recovery_status AS r
            ON d.database_id = r.database_id WHERE d.name = ?
    """,
        (plan["database"],),
    )
    require(
        all(type(db[key]) is int for key in ("major", "engine", "admin", "database_id")),
        "Incomplete SQL Server metadata",
    )
    require(
        db["major"] in (14, 15, 16, 17) and db["engine"] in (2, 3, 4),
        "Unsupported SQL Server version or edition",
    )
    require(db["admin"] == 1, "Complete visibility requires sysadmin")
    require(
        db["name"] == plan["database"]
        and db["database_id"] > 4
        and db["state_desc"] == "ONLINE"
        and db["replica_id"] is None
        and db["source_database_id"] is None,
        "Expected an online standalone user database",
    )
    plan["database_guid"] = _guid(db["database_guid"])
    path = plan["destination"]
    try:
        _storage.check_destination(path)
    except _storage.Refusal as exc:
        raise Refusal("Destination occupied or unsafe on this Minion") from exc
    (probe,) = _query(
        conn,
        r"""
        SELECT file_exists, file_is_a_directory, parent_directory_exists,
               (SELECT COUNT(*) FROM sys.master_files
                 WHERE UPPER(REPLACE(physical_name, '/', '\')) = UPPER(?)) AS used
          FROM sys.dm_os_file_exists(?)
    """,
        (path, path),
    )
    flags = ("file_exists", "file_is_a_directory", "parent_directory_exists")
    require(
        type(probe["used"]) is int
        and all(type(probe[key]) in (bool, int) for key in flags)
        and probe["file_exists"] == probe["file_is_a_directory"] == probe["used"] == 0
        and probe["parent_directory_exists"] == 1,
        "Destination unavailable to SQL Server",
    )
    return hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()


def apply(conn, plan, report):
    report["phase"] = "reserve"
    path = Path(plan["destination"])
    device = "DISK = " + _literal(plan["destination"])
    sql = (
        f"BACKUP DATABASE {quote_identifier(plan['database'])} TO {device} WITH COPY_ONLY, "
        "CHECKSUM, STOP_ON_ERROR, NOFORMAT, NOINIT, NOSKIP, "
        f"DESCRIPTION = {_literal(plan['description'])}, RETAINDAYS = {plan['retention_days']}"
    )
    # Fail atomically if another writer won the race after either preflight.
    # Only SQL Server writes backup bytes. Never delete on an uncertain outcome.
    with path.open("xb") as reserved:
        report["changed"] = True
        created = os.fstat(reserved.fileno())
    current = path.lstat()
    require(
        created.st_ino and os.path.samestat(created, current)
        and current.st_size == 0 and current.st_nlink == 1,
        "Cannot verify reserved media identity",
    )
    report["phase"] = "backup"
    _query(conn, sql)
    report["phase"] = "header"
    rows = _query(conn, "RESTORE HEADERONLY FROM " + device)
    current = path.lstat()
    require(
        os.path.samestat(created, current) and current.st_nlink == 1 and current.st_size > 0,
        "Reserved media changed identity, is linked or is empty",
    )
    require(len(rows) == 1, "Expected exactly one backup set")
    row = rows[0]
    require(
        row["DatabaseName"] == plan["database"]
        and _guid(row["BindingID"]) == plan["database_guid"]
        and row["BackupDescription"] == plan["description"]
        and type(row["Position"]) is int
        and row["Position"] == 1
        and type(row["BackupType"]) is int
        and row["BackupType"] == 1
        and row["IsCopyOnly"] is True
        and row["HasBackupChecksums"] is True
        and row["IsDamaged"] is False
        and row["HasIncompleteMetaData"] is False
        and row["IsSnapshot"] is False,
        "Backup header mismatch",
    )
    start, finish, expiry = row["BackupStartDate"], row["BackupFinishDate"], row["ExpirationDate"]
    require(
        all(isinstance(value, datetime) for value in (start, finish, expiry))
        and start <= finish < expiry
        and expiry.date() == start.date() + timedelta(days=plan["retention_days"]),
        "Backup retention mismatch",
    )
    report.update(
        verified=True,
        header=dict(
            backup_set_guid=_guid(row["BackupSetGUID"]),
            expiration_date=expiry.isoformat(),
            position=1,
        ),
    )
    return current  # verified file identity for optional caller cleanup
