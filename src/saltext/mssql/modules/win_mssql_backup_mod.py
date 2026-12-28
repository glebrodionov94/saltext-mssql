"""Native SQL Server backup and restore, including capability-gated S3 support."""
from __future__ import annotations
import logging
import ntpath
import re
from typing import Any
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils import _connection, _operation, _restore
from saltext.mssql.utils._discovery import s3_capability as _s3_capability
from saltext.mssql.utils._platform import is_windows
from saltext.mssql.utils._sql import execute_query, quote_identifier

log = logging.getLogger(__name__)
__virtualname__ = "win_mssql_backup"

def __virtual__():
    if not is_windows():
        return False, "win_mssql_backup is supported only on Windows Minions"
    return __virtualname__

def _limits(timeout, stats=0, position=None):
    if type(stats) is not int or not 0 <= stats <= 100:
        raise _MediaRefusal("stats must be an integer from 0 to 100")
    if type(timeout) is not int or not 0 <= timeout <= 86400:
        raise _MediaRefusal("timeout must be an integer from 0 to 86400")
    if position is not None and (type(position) is not int or not 1 <= position <= 32767):
        raise _MediaRefusal("position must be an integer from 1 to 32767")


def _selection(source, instance, position, options):
    url = isinstance(source, str) and source.lower().startswith("s3://")
    if url and position not in (None, 1):
        raise _MediaRefusal("URL media supports only position 1")
    device, path = _device(source, instance)
    if not url:
        _check_backup_disk(path)
        if position is not None:
            options.append(f"FILE = {position}")
    item = dict(source=path, url=url, position=position or 1)
    return device, path, (item, position is None)


def _run(statement, instance_name="MSSQLSERVER", timeout=0, restore_target=None, selection=None):
    conn = connect(instance_name, __pillar__, 30, "master")
    try:
        conn.timeout = timeout
        if restore_target is not None:
            _restore_target(conn, *restore_target)
        if selection is not None:
            item, single = selection
            try:
                _restore._header(conn, item, single=single)
            except _restore.Refusal as exc:
                raise _MediaRefusal(str(exc)) from None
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
        if info.get("result") is True:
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
        _limits(timeout, stats)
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
                     stats=10, timeout=0, *, confirm=False, position=None):
    """Restore immediately with confirm=True; there is no preview.

    Specify position (1-32767) for multi-set disks. URL accepts only set 1.
    Integer stats 0-100 (0 disables), timeout 0-86400 seconds (0 unlimited).
    Log stop_at is local YYYY-MM-DDTHH:MM:SS. Requires sysadmin. Use a new target for a full restore, or explicitly
    set replace=True to overwrite an existing user database. Snapshots and
    their sources are refused. Differential and log steps need a RESTORING
    target. Keep the catalog stable and verify media and file paths separately.
    A true result confirms command completion, not a validated recovery chain.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_backup.restore_database name=LabCopy source=C:/Lab/copy.bak confirm=True replace=False
    """
    database = None
    try:
        if confirm is not True:
            raise _MediaRefusal("Restoring a database requires confirm=True")
        if not _restore._name(name) or name.casefold() in (
            "master", "tempdb", "model", "msdb", "mssqlsystemresource"
        ):
            raise _MediaRefusal("Expected a valid user database name")
        database = name
        _limits(timeout, stats, position)
        for flag, value in (("replace", replace), ("no_recovery", no_recovery), ("checksum", checksum)):
            if not isinstance(value, bool):
                raise _MediaRefusal(f"{flag} must be a boolean")
        restore_type = restore_type.lower()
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
            try:
                _restore.stop_time(stop_at)
            except _restore.Refusal as exc:
                raise _MediaRefusal(str(exc)) from None
            options.append("STOPAT = " + _sql_literal(stop_at))
        if stats:
            options.append(f"STATS = {stats}")
        device_type, path, selection = _selection(source, instance_name, position, options)
        action = "RESTORE LOG" if restore_type == "log" else "RESTORE DATABASE"
        sql = f"{action} {quote_identifier(name)} FROM {device_type} = {_sql_literal(path)}"
        if options:
            sql += " WITH " + ", ".join(options)
        result = _run(sql, instance_name, timeout, (name, restore_type, replace), selection)
        return {"result": True, "database": name, "source": source, **result}
    except Exception as exc:
        return _media_failure("restore", exc, database=database)

def verify_backup(source, instance_name="MSSQLSERVER", checksum=True, timeout=0, *, position=None):
    """Run VERIFYONLY immediately. Multi-set disks require position (1-32767).

    URL accepts only set 1. Timeout is 0-86400 seconds (0 unlimited).
    A verified set is not proof of successful recovery.

    CLI Example:

    .. code-block:: bash

        salt 'sql-lab' win_mssql_backup.verify_backup source=C:/Lab/copy.bak position=1
    """
    try:
        if not isinstance(checksum, bool):
            raise _MediaRefusal("checksum must be a boolean")
        _limits(timeout, position=position)
        options = ["CHECKSUM"] if checksum else []
        device_type, path, selection = _selection(source, instance_name, position, options)
        sql = f"RESTORE VERIFYONLY FROM {device_type} = {_sql_literal(path)}"
        if options:
            sql += " WITH " + ", ".join(options)
        result = _run(sql, instance_name, timeout, None, selection)
        return {"result": True, "verified": True, "source": source, **result}
    except Exception as exc:
        return _media_failure("backup verification", exc, verified=False)

def _credential_name(name, s3_only):
    if not _restore._name(name) or type(s3_only) is not bool:
        raise ValueError("Invalid credential selector")
    if s3_only:
        _restore.s3_root(name)


def _credential(conn, name, s3_only):
    row, = execute_query(conn, """
        SELECT a.admin, c.name, c.credential_identity
        FROM (SELECT IS_SRVROLEMEMBER('sysadmin') AS admin) AS a
        LEFT JOIN sys.credentials AS c ON c.name = ?
    """, (name,))["rows"]
    if type(row["admin"]) is not int or row["admin"] != 1:
        raise ValueError("Cannot establish complete visibility")
    identity = row["credential_identity"]
    if row["name"] is None and identity is None:
        return None
    if (row["name"] != name or not isinstance(identity, str) or not identity
            or (s3_only and identity != "S3 Access Key")):
        raise ValueError("Unexpected credential")
    return dict(name=name, credential_identity=identity)


def credential_info(name, instance_name="MSSQLSERVER", *, s3_only=False):
    """Inspect exact SQL credential metadata as sysadmin, optionally requiring S3 identity.

    Return exists and item (null when absent). Secrets are not readable.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_backup.credential_info name=s3://store.invalid/lab
    """
    try:
        _credential_name(name, s3_only)
        conn = connect(instance_name, __pillar__, 5, "master")
        try:
            row = _credential(conn, name, s3_only)
        finally:
            conn.close()
        item = None
        if row is not None:
            item = dict(id={"name": name}, scope={"instance_name": instance_name}, settings={},
                        state={"credential_identity": row["credential_identity"]})
        return dict(result=True, exists=item is not None, item=item)
    except Exception:
        return {"result": False, "error": "Check sysadmin visibility, exact credential name and identity"}


def _target(profile, instance, expected):
    if not isinstance(profile, str) or not profile.strip():
        raise ValueError("Invalid credential profile")
    cfg = _connection.pillar_root(__pillar__).get("s3", {}).get("credentials", {}).get(profile)
    if not isinstance(cfg, dict):
        raise ValueError("Missing S3 credential profile")
    endpoint, bucket, access, secret = (
        cfg.get(key) for key in ("endpoint", "bucket", "access_key_id", "secret_key_id")
    )
    if not all(isinstance(v, str) and v for v in (endpoint, bucket, access, secret)):
        raise ValueError("Incomplete S3 credential profile")
    _restore.s3_root(f"s3://{endpoint}/{bucket}")
    if not all(re.fullmatch(r"[A-Za-z0-9]+", v) for v in (access, secret)):
        raise ValueError("Invalid credential material")
    name = f"s3://{endpoint}/{bucket}"
    if len(name) > 128 or (expected is not None and name != expected):
        raise ValueError("Credential name must match the exact Pillar URI")
    support = capabilities(instance)
    if support.get("result") is not True or support.get("s3_backup_supported") is not True:
        raise ValueError("Native SQL Server S3 connector unavailable")
    return name, access + ":" + secret


def _exists(name, instance):
    info = credential_info(name, instance)
    if info.get("result") is not True or type(info.get("exists")) is not bool:
        raise ValueError("Cannot inspect credential")
    item = info["item"]
    if info["exists"]:
        if (item["id"] != {"name": name} or item["scope"] != {"instance_name": instance}
                or item["state"]["credential_identity"] != "S3 Access Key"):
            raise ValueError("Unexpected credential name or identity")
    elif item is not None:
        raise ValueError("Contradictory credential metadata")
    return info["exists"]


def _invalid_credential():
    return _operation.outcome("failed", "Check credential target and boolean test or confirm flags",
                              stage="input", code="invalid_request")


def s3_credential_plan(profile, name, instance_name="MSSQLSERVER"):
    """Validate an exact profile URI and report exists with a creation plan or noop.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_backup.s3_credential_plan profile=lab name=s3://store.invalid/lab
    """
    if not name:
        return _invalid_credential()
    return _provision(profile, instance_name, name, False, True, False)


def _provision(profile, instance, expected, rotate, test, confirm):
    if (type(test) is not bool or type(confirm) is not bool or not (test or confirm)
            or (rotate and not expected)):
        return _invalid_credential()
    stage = "preflight"
    try:
        name, secret = _target(profile, instance, expected)
        present = _exists(name, instance)
        if rotate and (not present or expected != name):
            return _operation.outcome("failed", "Rotation requires an existing exact credential",
                                      stage=stage, code="missing_credential")
        if present and not rotate:
            return _operation.outcome("noop", "Credential already exists; secret left unchanged",
                                      credential_name=name, exists=True)
        delta = {"action": "rotate_secret"} if rotate else {"exists": {"old": False, "new": True}}
        if test:
            return _operation.outcome("planned", "Would rotate secret" if rotate else "Would create credential",
                                      delta, credential_name=name, exists=present)
        verb = "ALTER" if rotate else "CREATE"
        sql = (
            f"{verb} CREDENTIAL {quote_identifier(name)} "
            "WITH IDENTITY = 'S3 Access Key', SECRET = " + _sql_literal(secret)
        )
        stage = "statement"
        if _run(sql, instance, 30).get("result") is not True:
            raise RuntimeError
        stage = "verification"
        if not _exists(name, instance):
            raise RuntimeError
        return _operation.outcome("applied", "SQL command completed; verified credential metadata only",
                                  delta, credential_name=name, exists=True)
    except Exception:
        # Never pass driver exceptions through: they can contain the complete statement.
        return _operation.outcome("failed" if stage == "preflight" else "uncertain",
                                  "S3 credential operation failed or unverified; inspect SQL metadata",
                                  stage=stage, code="credential_unverified")


def create_s3_credential(profile, name=None, instance_name="MSSQLSERVER", confirm=False, test=False):
    """Preview or create from protected Pillar. An existing credential is a noop.

    Supply name to pin the exact URI. Apply requires confirm=True.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_backup.create_s3_credential profile=lab name=s3://store.invalid/lab test=True
    """
    return _provision(profile, instance_name, name, False, test, confirm)


def rotate_s3_credential(profile, name, instance_name="MSSQLSERVER", confirm=False, test=False):
    """Preview or explicitly replace a matching secret. Every confirmed apply rotates.

    SQL only exposes metadata for verification. Never retry an uncertain rotation blindly.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_backup.rotate_s3_credential profile=lab name=s3://store.invalid/lab test=True
    """
    return _provision(profile, instance_name, name, True, test, confirm)


def drop_credential(name, instance_name="MSSQLSERVER", confirm=False, *, s3_only=True, test=False):
    """Preview or drop an exact S3 credential as sysadmin. Absence is a noop.

    Apply requires confirm=True; s3_only=False allows general SQL credentials.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_backup.drop_credential name=s3://store.invalid/lab test=True
    """
    if type(confirm) is not bool or type(test) is not bool or not (test or confirm):
        return _invalid_credential()
    stage = "preflight"
    delta = {"exists": {"old": True, "new": False}}
    try:
        _credential_name(name, s3_only)
        conn = connect(instance_name, __pillar__, 5, "master")
        try:
            if _credential(conn, name, s3_only) is None:
                return _operation.outcome("noop", "Credential already absent", credential_name=name)
            if test:
                return _operation.outcome("planned", "Would drop credential", delta, credential_name=name)
            cursor = conn.cursor()
            try:
                stage = "statement"
                cursor.execute(f"DROP CREDENTIAL {quote_identifier(name)}")
                while cursor.nextset():
                    pass
                count = cursor.rowcount
            finally:
                cursor.close()
            stage = "verification"
            if _credential(conn, name, s3_only) is not None:
                raise RuntimeError("Not removed")
            stage = "close"
        finally:
            conn.close()
        return _operation.outcome("applied", "Verified credential absence", delta,
                                  credential_name=name, rowcount=count)
    except Exception:
        if stage == "close":
            return _operation.outcome("partial", "Verified credential absence but cleanup failed",
                                      delta, credential_name=name, stage=stage, code="cleanup_failed")
        return _operation.outcome("failed" if stage == "preflight" else "uncertain",
                                  "Credential removal failed or unverified; inspect SQL metadata",
                                  stage=stage, code="credential_unverified", outcome_unknown=stage != "preflight")
