"""Native SQL Server backup and restore, including capability-gated S3 support."""
from __future__ import annotations
import logging
import ntpath
import re
from typing import Any
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils import _connection, _restore
from saltext.mssql.utils._discovery import s3_capability as _s3_capability
from saltext.mssql.utils._platform import is_windows
from saltext.mssql.utils._sql import execute_query, quote_identifier

log = logging.getLogger(__name__)
__virtualname__ = "win_mssql_backup"

def __virtual__():
    if not is_windows():
        return False, "win_mssql_backup is supported only on Windows Minions"
    return __virtualname__

def _run(statement, instance_name="MSSQLSERVER", timeout=0, restore_target=None):
    conn = connect(instance_name, __pillar__, 30, "master")
    try:
        conn.timeout = max(0, int(timeout))
        if restore_target is not None:
            _restore_target(conn, *restore_target)
        cursor = conn.cursor()
        try:
            cursor.execute(statement)
            while cursor.nextset():
                pass
            return {"result": True, "rowcount": int(cursor.rowcount)}
        finally:
            cursor.close()
    finally:
        conn.close()

def _sql_literal(value: str) -> str:
    return "N'" + str(value).replace("'", "''") + "'"

def capabilities(instance_name="MSSQLSERVER"):
    """Detect native S3 backup support from live local SQL Server metadata."""
    try:
        info = __salt__["win_mssql.server_info"](instance_name)
        if info.get("result"):
            server = info["server"]
            return {"result": True, "instance_name": instance_name,
                    "product_version": server.get("product_version"), "edition": server.get("edition"),
                    **_s3_capability(server)}
    except Exception:
        pass
    return {"result": False, "error": "SQL Server metadata unavailable",
            "s3_status": "unavailable", "s3_backup_supported": False}


class _MediaRefusal(ValueError):
    """Only locally defined validation messages are safe to disclose."""


def _media_failure(operation, exc, **fields):
    # ODBC exceptions can contain the entire statement, including media URLs.
    error = str(exc) if isinstance(exc, _MediaRefusal) else f"Native {operation} failed"
    log.warning("Native %s failed: %s", operation, error)
    return {"result": False, "error": error, **fields}


def _device(destination, instance_name):
    if not isinstance(destination, str) or not destination.strip():
        raise _MediaRefusal("destination must be a non-empty path or s3:// URL")
    if destination.lower().startswith("s3://"):
        if len(destination) > 259:
            raise _MediaRefusal("SQL Server S3 backup URL cannot exceed 259 characters")
        try:
            _restore._url("s3://" + destination[5:])
        except _restore.Refusal:
            raise _MediaRefusal("Invalid native S3 URL") from None
        capability = capabilities(instance_name)
        if capability.get("result") is not True:
            raise _MediaRefusal("Unable to detect S3 capability")
        if capability.get("s3_backup_supported") is not True:
            raise _MediaRefusal("Native S3 backup is unsupported")
        return "URL", destination
    if not ntpath.isabs(destination):
        raise _MediaRefusal("Disk backup destination must be an absolute Windows path")
    # ntpath also treats protocol-relative URLs as absolute UNC paths.
    disk = destination.removeprefix("\\\\?\\")
    if re.search(r"[?\x00-\x1f]", disk) or re.match(r"//(?:[^/]*@|.*#)", disk):
        raise _MediaRefusal("Invalid Windows backup path")
    return "DISK", destination

def _check_backup_disk(path):
    """Require a file on a drive or UNC share, never a Windows device or stream."""
    disk = path.replace("/", "\\").removeprefix("\\\\?\\")
    if disk[:4].upper() == "UNC\\":
        disk = "\\\\" + disk[4:]
    if re.match(r"^[A-Za-z]:\\", disk):
        parts = disk[3:].split("\\")
    elif disk.startswith("\\\\"):
        parts = disk[2:].split("\\")
        if len(parts) < 3 or "@" in parts[0]:
            raise _MediaRefusal("Expected a UNC share and backup file")
    else:
        raise _MediaRefusal("Expected a drive-qualified or UNC backup path")
    for part in parts:
        if (not part or part.endswith((".", " ")) or re.search(r'[<>:"|?*\x00-\x1f]', part)
                or re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:LPT|COM)[0-9¹²³]",
                                part.split(".")[0].rstrip(), re.I)):
            raise _MediaRefusal("Unsafe Windows backup path")


def backup_database(name, destination, backup_type="full", instance_name="MSSQLSERVER",
                    compression=False, checksum=True, copy_only=False, stats=10, timeout=0):
    """Run a native SQL Server backup to disk or native S3 URL.

    Runs immediately, without preview. A successful result identifies the
    destination, not a verified recovery point. Use a unique file: an existing
    disk file may receive another set. S3 uses SQL Server's native connector.
    Specify literal booleans for compression, checksum and copy_only (full only).
    Use integer stats (0-100) and timeout seconds (0-86400; 0 means no limit).

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_backup.backup_database name=Sales destination=C:/Lab/sales-once.bak copy_only=True checksum=True timeout=600
    """
    database = None
    try:
        if not _restore._name(name):
            raise _MediaRefusal("Invalid database name")
        database = name
        for flag, value in (
            ("checksum", checksum), ("compression", compression), ("copy_only", copy_only)
        ):
            if not isinstance(value, bool):
                raise _MediaRefusal(f"{flag} must be a boolean")
        if type(stats) is not int or not 0 <= stats <= 100:
            raise _MediaRefusal("stats must be an integer from 0 to 100")
        if type(timeout) is not int or not 0 <= timeout <= 86400:
            raise _MediaRefusal("timeout must be an integer from 0 to 86400")
        backup_type = str(backup_type).lower()
        if backup_type not in {"full", "differential", "log"}:
            raise _MediaRefusal("backup_type must be full, differential, or log")
        if copy_only and backup_type != "full":
            raise _MediaRefusal("copy_only is supported only for full backups")
        device_type, path = _device(destination, instance_name)
        if device_type == "DISK":
            _check_backup_disk(path)
        options = []
        if backup_type == "differential":
            options.append("DIFFERENTIAL")
        if copy_only:
            options.append("COPY_ONLY")
        if compression:
            options.append("COMPRESSION")
        if checksum:
            options.append("CHECKSUM")
        if stats:
            options.append(f"STATS = {stats}")
        action = "BACKUP LOG" if backup_type == "log" else "BACKUP DATABASE"
        sql = f"{action} {quote_identifier(name)} TO {device_type} = {_sql_literal(path)}"
        if options:
            sql += " WITH " + ", ".join(options)
        result = _run(sql, instance_name, timeout)
        return {"result": True, "database": name, "backup_type": backup_type,
                "destination": destination, "destination_type": device_type, **result}
    except Exception as exc:
        return _media_failure("backup", exc, database=database)

def _restore_target(conn, name, restore_type, replace):
    rows = _restore._query(conn, """
        SELECT a.admin, d.name, d.database_id, d.source_database_id, d.state_desc,
               (SELECT COUNT_BIG(*) FROM sys.databases AS s
                WHERE s.source_database_id = d.database_id) AS dependents
        FROM (SELECT IS_SRVROLEMEMBER('sysadmin') AS admin) AS a
        LEFT JOIN sys.databases AS d ON d.name = ?
        """, (name,))
    row, = rows
    if type(row["admin"]) is not int or row["admin"] != 1:
        raise _MediaRefusal("Restore requires sysadmin for complete snapshot visibility")
    if type(row["dependents"]) is not int or row["dependents"] != 0:
        raise _MediaRefusal("Cannot exclude dependent database snapshots")
    if all(row[key] is None for key in ("database_id", "name", "source_database_id", "state_desc")):
        if replace or restore_type != "full":
            raise _MediaRefusal("A new database requires a full restore without replace")
        return
    if (type(row["database_id"]) is not int or row["database_id"] <= 4
            or row["name"] != name or row["source_database_id"] is not None):
        raise _MediaRefusal("Expected an exact user database target, not a snapshot")
    if restore_type == "full":
        if not replace:
            raise _MediaRefusal("Full restore to an existing database requires replace=True")
    elif row["state_desc"] != "RESTORING":
        raise _MediaRefusal("Differential and log restores require a RESTORING target")

def restore_database(name, source, instance_name="MSSQLSERVER", restore_type="full",
                     replace=False, no_recovery=False, checksum=True, stop_at=None,
                     stats=10, timeout=0, *, confirm=False):
    """Restore immediately with confirm=True; there is no preview.

    Requires sysadmin. Use a new target for a full restore, or explicitly
    set replace=True to overwrite an existing user database. Snapshots and
    their sources are refused. Differential and log steps need a RESTORING
    target. Keep the catalog stable and verify media and file paths separately.
    A true result confirms command completion, not a validated recovery chain.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_backup.restore_database name=LabCopy source=C:/Lab/copy.bak confirm=True replace=False
    """
    try:
        if confirm is not True:
            raise _MediaRefusal("Restoring a database requires confirm=True")
        if not _restore._name(name) or name.casefold() in (
            "master", "tempdb", "model", "msdb", "mssqlsystemresource"
        ):
            raise _MediaRefusal("Expected a valid user database name")
        for flag, value in (("replace", replace), ("no_recovery", no_recovery), ("checksum", checksum)):
            if not isinstance(value, bool):
                raise _MediaRefusal(f"{flag} must be a boolean")
        device_type, path = _device(source, instance_name)
        restore_type = str(restore_type).lower()
        if restore_type not in {"full", "differential", "log"}:
            raise _MediaRefusal("restore_type must be full, differential, or log")
        if stop_at is not None and restore_type != "log":
            raise _MediaRefusal("stop_at is valid only for transaction-log restores")
        if replace and restore_type != "full":
            raise _MediaRefusal("replace is valid only for full restores")
        options = []
        if replace:
            options.append("REPLACE")
        if no_recovery:
            options.append("NORECOVERY")
        if checksum:
            options.append("CHECKSUM")
        if stop_at is not None:
            options.append("STOPAT = " + _sql_literal(str(stop_at)))
        if stats:
            options.append(f"STATS = {max(1, min(int(stats), 100))}")
        action = "RESTORE LOG" if restore_type == "log" else "RESTORE DATABASE"
        sql = f"{action} {quote_identifier(name)} FROM {device_type} = {_sql_literal(path)}"
        if options:
            sql += " WITH " + ", ".join(options)
        result = _run(sql, instance_name, timeout, (name, restore_type, replace))
        return {"result": True, "database": name, "source": source, **result}
    except Exception as exc:
        return _media_failure("restore", exc, database=name)

def verify_backup(source, instance_name="MSSQLSERVER", checksum=True, timeout=0):
    """Run RESTORE VERIFYONLY using SQL Server's native backup engine."""
    try:
        if not isinstance(checksum, bool):
            raise _MediaRefusal("checksum must be a boolean")
        device_type, path = _device(source, instance_name)
        sql = f"RESTORE VERIFYONLY FROM {device_type} = {_sql_literal(path)}"
        if checksum:
            sql += " WITH CHECKSUM"
        result = _run(sql, instance_name, timeout)
        return {"result": True, "verified": True, "source": source, **result}
    except Exception as exc:
        return _media_failure("backup verification", exc, verified=False)

def credential_info(name, instance_name="MSSQLSERVER"):
    """Inspect SQL Server credential metadata without exposing its secret."""
    try:
        conn = connect(instance_name, __pillar__, 5, "master")
        try:
            data = execute_query(
                conn,
                "SELECT name, credential_identity FROM sys.credentials WHERE name = ?",
                (name,),
            )["rows"]
        finally:
            conn.close()
        return {"result": True, "exists": bool(data), "credential": data[0] if data else None}
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def _target(profile, instance, expected):
    cfg = _connection.pillar_root(__pillar__).get("s3", {}).get("credentials", {}).get(profile)
    if not isinstance(cfg, dict):
        raise ValueError("Missing S3 credential profile")
    endpoint, bucket, access, secret = (
        cfg.get(key) for key in ("endpoint", "bucket", "access_key_id", "secret_key_id")
    )
    if not all(isinstance(v, str) and v for v in (endpoint, bucket, access, secret)):
        raise ValueError("Incomplete S3 credential profile")
    host, _, port = endpoint.partition(":")
    if not all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", x) for x in host.split(".")):
        raise ValueError("Invalid endpoint host")
    if ":" in endpoint and (not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535):
        raise ValueError("Invalid endpoint port")
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket) or ".." in bucket:
        raise ValueError("Invalid bucket")
    if not all(re.fullmatch(r"[A-Za-z0-9]+", v) for v in (access, secret)):
        raise ValueError("Invalid credential material")
    name = f"s3://{endpoint}/{bucket}"
    if len(name) > 128 or (expected is not None and name != expected):
        raise ValueError("Credential name must match the exact Pillar URI")
    support = capabilities(instance)
    if not support.get("result") or support.get("s3_backup_supported") is not True:
        raise ValueError("Native SQL Server S3 connector unavailable")
    return name, access + ":" + secret


def _exists(name, instance):
    info = credential_info(name, instance)
    if info.get("result") is not True or type(info.get("exists")) is not bool:
        raise ValueError("Cannot inspect credential")
    if info["exists"]:
        row = info["credential"]
        if row["name"] != name or row["credential_identity"] != "S3 Access Key":
            raise ValueError("Unexpected credential name or identity")
    return info["exists"]


def s3_credential_plan(profile, name, instance_name="MSSQLSERVER"):
    """Validate the requested URI and return only native SQL credential metadata."""
    try:
        target, _ = _target(profile, instance_name, name)
        if name != target:
            raise ValueError("Missing name")
        return {"result": True, "credential_name": target, "exists": _exists(target, instance_name)}
    except Exception:
        return {"result": False, "error": "Check S3 profile, exact URI, native connector support and SQL identity"}


def _provision(profile, instance, expected, rotate):
    try:
        name, secret = _target(profile, instance, expected)
        present = _exists(name, instance)
        if rotate and (not present or expected != name):
            return {"result": False, "error": "Rotation requires an existing exact credential"}
        if present and not rotate:
            return {"result": True, "changed": False, "credential_name": name}
        verb = "ALTER" if rotate else "CREATE"
        sql = (
            f"{verb} CREDENTIAL {quote_identifier(name)} "
            "WITH IDENTITY = 'S3 Access Key', SECRET = " + _sql_literal(secret)
        )
        if _run(sql, instance, 30).get("result") is not True or not _exists(name, instance):
            raise RuntimeError("Credential not verified")
        return {"result": True, "changed": True, "credential_name": name}
    except Exception:
        # Driver diagnostics may include the whole statement, including SECRET.
        return {"result": False, "error": "S3 credential operation failed or unverified; inspect SQL metadata"}


def create_s3_credential(profile, instance_name="MSSQLSERVER", confirm=False, expected_name=None):
    """Create from protected Pillar without replacing existing secrets. Requires confirm=True."""
    if confirm is not True:
        return {"result": False, "error": "Creating a credential requires confirm=True"}
    return _provision(profile, instance_name, expected_name, False)


def rotate_s3_credential(profile, name, instance_name="MSSQLSERVER", confirm=False):
    """Immediately replace a matching credential secret. SQL only exposes metadata for verification.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_backup.rotate_s3_credential profile=lab name=s3://store.invalid/lab confirm=True
    """
    if confirm is not True or not name:
        return {"result": False, "error": "Rotation requires an exact name and confirm=True"}
    return _provision(profile, instance_name, name, True)


def drop_credential(name, instance_name="MSSQLSERVER", confirm=False):
    """Drop a SQL Server credential only with explicit confirmation."""
    if confirm is not True:
        return {"result": False, "error": "Dropping a credential requires confirm=True"}
    try:
        existing = credential_info(name, instance_name)
        if not existing.get("result"):
            return existing
        if not existing.get("exists"):
            return {"result": True, "changed": False, "credential_name": name}
        result = _run(f"DROP CREDENTIAL {quote_identifier(name)}", instance_name)
        return {"result": True, "changed": True, "credential_name": name, **result}
    except Exception as exc:
        return {"result": False, "error": str(exc)}
