"""Native SQL Server backup and restore, including capability-gated S3 support."""
from __future__ import annotations
import logging
import ntpath
import re
from typing import Any
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows
from saltext.mssql.utils._sql import execute_query, quote_identifier

log = logging.getLogger(__name__)
__virtualname__ = "win_mssql_backup"

def __virtual__():
    if not is_windows():
        return False, "win_mssql_backup is supported only on Windows Minions"
    return __virtualname__

def _run(statement, instance_name="MSSQLSERVER", timeout=0):
    conn = connect(instance_name, __pillar__, 30, "master")
    try:
        conn.timeout = max(0, int(timeout))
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
    """Detect native S3 backup support from the local SQL Server build and edition."""
    try:
        info = __salt__["win_mssql.server_info"](instance_name)
        if not info.get("result"):
            return {"result": False, "error": info.get("error", "Unable to inspect SQL Server")}
        server = info.get("server", {})
        version = str(server.get("product_version") or "")
        try:
            major = int(version.split(".", 1)[0])
        except (TypeError, ValueError):
            major = 0
        edition = str(server.get("edition") or "")
        express = "express" in edition.casefold() or server.get("engine_edition") == 4
        supported = major >= 16 and not express
        reason = None
        if major < 16:
            reason = "Native S3 backup requires SQL Server 2022 (16.x) or later."
        elif express:
            reason = "SQL Server Express editions do not support native S3 backup."
        return {
            "result": True,
            "instance_name": instance_name,
            "product_version": version,
            "edition": edition,
            "s3_backup_supported": supported,
            "reason": reason,
        }
    except Exception as exc:
        log.warning("Unable to detect native SQL Server S3 capability: %s", exc)
        return {"result": False, "error": str(exc)}

def _device(destination, instance_name):
    if not isinstance(destination, str) or not destination.strip():
        raise ValueError("destination must be a non-empty path or s3:// URL")
    if destination.lower().startswith("s3://"):
        capability = capabilities(instance_name)
        if not capability.get("result"):
            raise RuntimeError(capability.get("error", "Unable to detect S3 capability"))
        if not capability.get("s3_backup_supported"):
            raise RuntimeError(capability.get("reason") or "Native S3 backup is unsupported")
        if len(destination) > 259:
            raise ValueError("SQL Server S3 backup URL cannot exceed 259 characters")
        return "URL", destination
    if not ntpath.isabs(destination):
        raise ValueError("Disk backup destination must be an absolute Windows path")
    return "DISK", destination

def backup_database(name, destination, backup_type="full", instance_name="MSSQLSERVER",
                    compression=False, checksum=True, copy_only=False, stats=10, timeout=0):
    """Run a native SQL Server backup to disk or native S3 URL.

    S3 uses only SQL Server's built-in S3 connector. No external uploader is used.
    """
    try:
        device_type, path = _device(destination, instance_name)
        backup_type = str(backup_type).lower()
        if backup_type not in {"full", "differential", "log"}:
            raise ValueError("backup_type must be full, differential, or log")
        if copy_only and backup_type != "full":
            raise ValueError("copy_only is supported only for full backups")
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
            options.append(f"STATS = {max(1, min(int(stats), 100))}")
        action = "BACKUP LOG" if backup_type == "log" else "BACKUP DATABASE"
        sql = f"{action} {quote_identifier(name)} TO {device_type} = {_sql_literal(path)}"
        if options:
            sql += " WITH " + ", ".join(options)
        result = _run(sql, instance_name, timeout)
        return {"result": True, "database": name, "backup_type": backup_type,
                "destination": destination, "destination_type": device_type, **result}
    except Exception as exc:
        log.warning("Native backup failed for database %s: %s", name, exc)
        return {"result": False, "error": str(exc), "database": name, "destination": destination}

def restore_database(name, source, instance_name="MSSQLSERVER", restore_type="full",
                     replace=False, no_recovery=False, checksum=True, stop_at=None,
                     stats=10, timeout=0, *, confirm=False):
    """Restore only with explicit consent. Only full restores allow replacement."""
    try:
        if confirm is not True:
            raise ValueError("Restoring a database requires confirm=True")
        for flag, value in (("replace", replace), ("no_recovery", no_recovery), ("checksum", checksum)):
            if not isinstance(value, bool):
                raise ValueError(f"{flag} must be a boolean")
        device_type, path = _device(source, instance_name)
        restore_type = str(restore_type).lower()
        if restore_type not in {"full", "differential", "log"}:
            raise ValueError("restore_type must be full, differential, or log")
        if stop_at is not None and restore_type != "log":
            raise ValueError("stop_at is valid only for transaction-log restores")
        if replace and restore_type != "full":
            raise ValueError("replace is valid only for full restores")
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
        result = _run(sql, instance_name, timeout)
        return {"result": True, "database": name, "source": source, **result}
    except Exception as exc:
        log.warning("Native restore failed for database %s: %s", name, exc)
        return {"result": False, "error": str(exc), "database": name, "source": source}

def verify_backup(source, instance_name="MSSQLSERVER", checksum=True, timeout=0):
    """Run RESTORE VERIFYONLY using SQL Server's native backup engine."""
    try:
        device_type, path = _device(source, instance_name)
        sql = f"RESTORE VERIFYONLY FROM {device_type} = {_sql_literal(path)}"
        if checksum:
            sql += " WITH CHECKSUM"
        result = _run(sql, instance_name, timeout)
        return {"result": True, "verified": True, "source": source, **result}
    except Exception as exc:
        log.warning("Native backup verification failed for %s: %s", source, exc)
        return {"result": False, "verified": False, "error": str(exc), "source": source}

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
    cfg = __pillar__.get("win_mssql", {}).get("s3", {}).get("credentials", {}).get(profile)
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
