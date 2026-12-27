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
        cursor = conn.cursor()
        try:
            cursor.timeout = max(0, int(timeout))
            cursor.execute(statement)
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

def create_s3_credential(profile, instance_name="MSSQLSERVER", confirm=False):
    """Create the SQL Server credential from a protected Pillar profile.

    Pillar shape:
      win_mssql:
        s3:
          credentials:
            primary:
              endpoint: minio.example.net:9000
              bucket: sql-backups
              access_key_id: ACCESSKEY
              secret_key_id: SECRETKEY
    """
    if confirm is not True:
        return {"result": False, "error": "Creating a credential requires confirm=True"}
    try:
        cfg = __pillar__.get("win_mssql", {}).get("s3", {}).get("credentials", {}).get(profile, {})
        endpoint = str(cfg.get("endpoint", "")).strip()
        bucket = str(cfg.get("bucket", "")).strip()
        access = str(cfg.get("access_key_id", "")).strip()
        secret = str(cfg.get("secret_key_id", "")).strip()
        if not endpoint or "://" in endpoint or "/" in endpoint:
            raise ValueError("Pillar endpoint must be host[:port], without a scheme or path")
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket):
            raise ValueError("Pillar bucket is not a valid S3 bucket name")
        if not re.fullmatch(r"[A-Za-z0-9]+", access) or not re.fullmatch(r"[A-Za-z0-9]+", secret):
            raise ValueError("S3 Access Key ID and Secret Key ID must be alphanumeric; secret cannot contain ':'")
        credential_name = f"s3://{endpoint}/{bucket}"
        if len(credential_name.encode("utf-16-le")) // 2 > 128:
            raise ValueError("SQL Server credential name cannot exceed 128 UTF-16 characters")
        existing = credential_info(credential_name, instance_name)
        if not existing.get("result"):
            raise RuntimeError(existing.get("error", "Unable to inspect SQL credentials"))
        if existing.get("exists"):
            return {"result": True, "changed": False, "credential_name": credential_name}
        secret_value = access + ":" + secret
        sql = (
            f"CREATE CREDENTIAL {quote_identifier(credential_name)} "
            "WITH IDENTITY = 'S3 Access Key', SECRET = " + _sql_literal(secret_value)
        )
        result = _run(sql, instance_name)
        return {"result": True, "changed": True, "credential_name": credential_name, **result}
    except Exception as exc:
        log.warning("Unable to create native SQL Server S3 credential for profile %s: %s", profile, exc)
        return {"result": False, "error": str(exc)}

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
