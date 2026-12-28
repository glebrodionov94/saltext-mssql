"""Inventory and reconcile local SQL Server data files, logs and filegroups."""

from saltext.mssql.utils import _storage
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._database import failure as _failure, progress as _progress
from saltext.mssql.utils._operation import outcome as _outcome
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_storage"


def __virtual__():
    if not is_windows():
        return False, "win_mssql_storage requires Windows"
    return __virtualname__


def info(name, instance_name="MSSQLSERVER"):
    """Return result, database, files (KB or %), filegroups and default_filegroup.
    The settings patch uses min_size floors, not exact sizes or file paths.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_storage.info name=Lab instance_name=MSSQLSERVER
    """
    try:
        _storage.ident(name)
        conn = connect(instance_name, __pillar__, 15, name)
        try:
            current = _storage.snapshot(conn, name)
            return {"result": True, "exists": True, "item": {
                "id": {"name": name}, "scope": {"instance_name": instance_name},
                "state": current, "settings": _storage.settings(conn, current),
            }}
        finally:
            conn.close()
    except _storage.Refusal as exc:
        return {"result": False, "error": str(exc)}
    except Exception:
        return {"result": False, "error": "Cannot read storage; check database status and access"}


def manage(name, settings, allow_remove=False,
           instance_name="MSSQLSERVER", test=True, confirm=False):
    """Return result and ordered changes (plan by default, verified progress on apply).

    Use test=False and confirm=True to write. Removals also require allow_remove=True.
    Use min_size for a floor or size for an exact size, never both.
    No shrink, move, emptying or retry is performed. Inspect phase and uncertain on failure.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_storage.manage name=Lab settings='{"files":{"data":{"growth":"64MB"}}}' test=True
    """
    status = _progress(test)
    changes = {}
    step = "read catalog"
    try:
        _storage.ident(name)
        if type(test) is not bool or type(confirm) is not bool or (not test and not confirm):
            raise _storage.Refusal("Writes require test=False and confirm=True")
        _storage.validate(settings, allow_remove)
        default_filegroup = settings.get("default_filegroup")
        args = (settings.get("files"), settings.get("filegroups"), default_filegroup, allow_remove)
        conn = connect(instance_name, __pillar__, 15, name)
        try:
            before = _storage.snapshot(conn, name)
            todo = _storage.plan(conn, before, *args)
            if test:
                if not todo:
                    return _outcome("noop", "Storage already matches", **_progress(test, "noop"))
                plan = {}
                for key, diff, _ in todo:
                    _storage.record(plan, key, diff)
                return _outcome("planned", "Storage would change", plan, **_progress(test, "preview"))
            for index, (step, diff, sql) in enumerate(todo):
                if step == "default_filegroup":
                    fresh = _storage.snapshot(conn, name)
                    _storage.check_identity(before, fresh, step)
                    remaining = _storage.plan(conn, fresh, *args)
                    before = fresh
                    if remaining == todo[index + 1:]:
                        # Another session already selected the requested default.
                        continue
                    if remaining != todo[index:]:
                        raise _storage.Refusal("Storage plan changed before default filegroup switch")
                cursor = conn.cursor()
                try:
                    guard, params = _storage.write_guard(before, step, default_filegroup)
                    status.update(phase="write", uncertain=True)
                    cursor.execute(guard + sql, params)
                    while cursor.nextset():
                        pass
                finally:
                    cursor.close()
                status["phase"] = "verify"
                after = _storage.snapshot(conn, name)
                _storage.check_step(before, after, step, diff)
                _storage.record(changes, step, diff)
                status.update(phase="recheck", uncertain=False)
                if _storage.plan(conn, after, *args) != todo[index + 1:]:
                    raise _storage.Refusal(f"Readback mismatch after {step}; inspect storage")
                before = after
            if not changes:
                return _outcome("noop", "Storage already matches", **_progress(test, "noop"))
            return _outcome("applied", "Storage changes verified", changes, **_progress(test, "complete"))
        finally:
            conn.close()
    except _storage.Refusal as exc:
        return _failure(status, str(exc), changes)
    except Exception:
        return _failure(status, f"Storage step {step} failed; check DB state, space, permissions and file use", changes)


_VOLUME_ACCESS = """
SELECT CASE WHEN HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW ANY DEFINITION') = 1
    AND HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW ANY DATABASE') = 1
    AND CASE WHEN CONVERT(int, SERVERPROPERTY('ProductMajorVersion')) >= 16
             THEN HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW SERVER PERFORMANCE STATE')
             ELSE HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW SERVER STATE') END = 1
    THEN 1 ELSE 0 END
"""

_VOLUME_FILES = """
WITH files AS (
    SELECT f.database_id, f.file_id, f.size,
           CASE WHEN d.state = 0 AND f.state = 0 THEN 1 ELSE 0 END AS usable
    FROM sys.master_files AS f
    LEFT JOIN sys.databases AS d ON d.database_id = f.database_id
    WHERE f.database_id <> 2 AND f.type IN (0, 1)
    UNION ALL
    SELECT 2, file_id, size, CASE WHEN state = 0 THEN 1 ELSE 0 END
    FROM tempdb.sys.database_files WHERE type IN (0, 1)
)
SELECT v.volume_mount_point, v.file_system_type, v.total_bytes, v.available_bytes, f.size
FROM files AS f
OUTER APPLY sys.dm_os_volume_stats(f.database_id, f.file_id) AS v
WHERE f.usable = 1
UNION ALL
SELECT NULL, NULL, NULL, NULL, size FROM files WHERE usable = 0
"""


def _volume_summary(rows):
    if not rows:
        return {"result": False, "error": "No visible SQL files; check catalog access"}
    mounts = {}
    unavailable = 0
    for mount, filesystem, total, available, pages in rows:
        if not mount or not mount.strip():
            unavailable += 1
            continue
        key = mount.lower()
        entry = mounts.setdefault(key, {
            "mount_point": mount,
            "file_system_type": filesystem,
            "total_bytes": total,
            "available_bytes": available,
            "file_count": 0,
            "sql_allocated_bytes": 0,
        })
        entry["file_count"] += 1
        entry["sql_allocated_bytes"] += pages * 8192
        if entry["file_system_type"] is None:
            entry["file_system_type"] = filesystem
        if entry["total_bytes"] is None:
            entry["total_bytes"] = total
        previous = entry["available_bytes"]
        if available is not None and (previous is None or available < previous):
            entry["available_bytes"] = available
    return {
        "result": True,
        "volumes": [mounts[key] for key in sorted(mounts)],
        "unavailable_file_count": unavailable,
    }


def volumes(instance_name="MSSQLSERVER"):
    """Return result, volumes by Windows mount point and unavailable_file_count.

    Count visible ROWS and LOG files only. SQL allocation is logical file size
    (current tempdb, not restart settings), not physical use by sparse files.
    Offline files and files without a mount count separately. Available bytes
    are the lowest sample per mount. Missing statistics remain null.
    Requires VIEW ANY DATABASE, VIEW ANY
    DEFINITION and VIEW SERVER STATE (VIEW SERVER PERFORMANCE STATE on
    SQL Server 2022 and later). Read failures return result False and error.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_storage.volumes instance_name=MSSQLSERVER
    """
    try:
        conn = connect(instance_name, __pillar__, 15, "master")
        try:
            cursor = conn.cursor()
            try:
                cursor.execute(_VOLUME_ACCESS)
                if cursor.fetchone()[0] != 1:
                    return {"result": False, "error": "Insufficient volume inventory permissions"}
                cursor.execute(_VOLUME_FILES)
                return _volume_summary(list(cursor))
            finally:
                cursor.close()
        finally:
            conn.close()
    except Exception:
        return {"result": False, "error": "Cannot read SQL volumes; check permissions and storage"}
