"""One-shot local COPY_ONLY to new files; never replace an existing database."""

import os
import shutil
from collections import Counter
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from saltext.mssql.utils import _connection, _media, _restore, _storage
from saltext.mssql.utils._database import progress, failure
from saltext.mssql.utils._operation import outcome
from saltext.mssql.utils._restore import Refusal, _name, _path, _query, require


def _files(conn, source, destination, data, log, backup):
    rows = _query(
        conn,
        """
        SELECT f.file_id, f.name, f.type, f.state, f.size, d.is_read_only,
               d.user_access, d.is_encrypted, d.is_in_standby
        FROM sys.master_files f JOIN sys.databases d ON d.database_id=f.database_id
        WHERE d.name=? ORDER BY f.file_id
    """,
        (source,),
    )
    move = {}
    space = Counter()
    require({r["type"] for r in rows} == {0, 1}, "Expected ROWS and LOG files only")
    for r in rows:
        require(
            r["state"] == r["user_access"] == 0
            and r["is_read_only"] is False
            and r["is_encrypted"] is False
            and r["is_in_standby"] is False
            and r["size"] > 0,
            "Expected online writable unencrypted database",
        )
        num = r["file_id"]
        folder = log if r["type"] else data
        suffix = f"_log{num}.ldf" if r["type"] else (".mdf" if num == 1 else f"_data{num}.ndf")
        target = _path(str(Path(folder) / (destination + suffix)))
        _storage.check_destination(target)
        move[r["name"]] = target
        space[Path(target).drive.upper()] += r["size"] * 8192
    require(len(move) == len(rows), "Ambiguous file names")
    space[Path(backup).drive.upper()] += sum(space.values())
    for drive, amount in space.items():
        require(shutil.disk_usage(drive + "\\").free >= amount, "Insufficient estimated free space")
    return move


def _cleanup(path, stamp):
    current = path.lstat()
    require(
        os.path.samestat(stamp, current)
        and current.st_nlink == 1
        and current.st_size == stamp.st_size
        and current.st_mtime_ns == stamp.st_mtime_ns,
        "Temporary file changed; not removed",
    )
    path.unlink()


def run(pillar, source, destination, instance, data, log, overwrite, timeout, confirm, test):
    result = progress(test, "input")
    changes = {}
    work = dict(plan=[], verified_media=[], completed_steps=[])
    try:
        require(
            type(test) is bool and type(confirm) is bool and (test or confirm),
            "Use test=True or confirm=True",
        )
        require(overwrite is False, "Overwrite is not supported; choose a new name")
        _restore.validate_connection(instance, timeout)
        for name in (source, destination):
            require(
                _name(name) and name.casefold() not in {"master", "model", "msdb", "tempdb"},
                "Expected a user database",
            )
        require(
            source.casefold() != destination.casefold()
            and not destination.endswith(".")
            and not set(destination).intersection('\\/:*?"<>|'),
            "Expected a distinct safe target",
        )
        for folder in (data, log):
            if folder is not None:
                _path(folder.rstrip("/\\"))
        result.update(
            source=source, destination=destination, instance_name=instance, phase="catalog"
        )
        with closing(_connection.connect(instance, pillar, 30, "master")) as conn:
            conn.timeout = timeout
            (defaults,) = _query(
                conn,
                """
                SELECT CONVERT(nvarchar(4000),SERVERPROPERTY('InstanceDefaultDataPath')) AS data_dir,
                       CONVERT(nvarchar(4000),SERVERPROPERTY('InstanceDefaultLogPath')) AS log_dir,
                       CONVERT(nvarchar(4000),SERVERPROPERTY('InstanceDefaultBackupPath')) AS backup_dir,
                       CONVERT(int,SERVERPROPERTY('IsClustered')) AS is_clustered
            """,
            )
            require(
                defaults["is_clustered"] == 0 and defaults["backup_dir"],
                "Standalone instance with default backup directory required",
            )
            token = "saltext_copy_" + uuid4().hex
            path = Path(defaults["backup_dir"]) / (token + ".bak")
            plan = _media.inputs(source, str(path), token, 1, instance, timeout)
            identity = _media.preflight(conn, plan)
            move = _files(
                conn,
                source,
                destination,
                data or defaults["data_dir"],
                log or defaults["log_dir"],
                str(path),
            )
            media, move = _restore.inputs(
                destination, source, [dict(source=str(path), position=1)], move, instance, timeout
            )
            _restore._vacant(conn, destination, move)
            result.update(files=list(move.values()), phase="preview")
            delta = {"database": {"old": None, "new": destination}}
            if test:
                return outcome("planned", "Copy planned; no files or database created", delta, **result)
            result["phase"] = "recheck"
            require(_media.preflight(conn, plan) == identity, "Source changed")
            result.update(phase="backup", uncertain=True)
            stamp = _media.apply(conn, plan, work)
            headers = _restore.preflight(conn, work, destination, source, media, move, None)
            require(
                work["plan"][0]["backup_set_guid"] == work["header"]["backup_set_guid"],
                "Temporary media changed",
            )
            _restore.apply(conn, work, destination, media, move, headers)
            changes = delta
            (db,) = _query(
                conn,
                """
                SELECT name, state_desc AS state, recovery_model_desc AS recovery_model,
                       compatibility_level, is_read_only, user_access FROM sys.databases WHERE database_id=?
            """,
                (work["checks"]["database_id"],),
            )
            require(
                db["name"] == destination
                and db["state"] == "ONLINE"
                and db["is_read_only"] is False
                and db["user_access"] == 0,
                "Copy not verified writable",
            )
            result["database"] = db
            work["phase"] = "cleanup"
            _cleanup(path, stamp)
            work["changed"] = False
            work["phase"] = "close"
        result.update(uncertain=False, phase="complete")
        return outcome("applied", "Independent database copy created", changes, **result)
    except (Refusal, _storage.Refusal) as exc:
        message = str(exc)
    except Exception:
        message = "Copy failed; inspect the catalog and files before retrying"
    result["phase"] = work.get("phase", result["phase"])
    if work.get("changed"):
        result["temporary_file"] = str(path)
    return failure(result, message, changes)
