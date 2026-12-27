"""Inventory and reconcile local SQL Server data files, logs and filegroups."""

from saltext.mssql.utils import _storage
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_storage"


def __virtual__():
    if not is_windows():
        return False, "win_mssql_storage requires Windows"
    return __virtualname__


def info(name, instance_name="MSSQLSERVER"):
    """Return result, database, files (KB or %), filegroups and default_filegroup.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_storage.info name=Lab instance_name=MSSQLSERVER
    """
    try:
        _storage.ident(name)
        conn = connect(instance_name, __pillar__, 15, name)
        try:
            return {"result": True, **_storage.snapshot(conn, name)}
        finally:
            conn.close()
    except _storage.Refusal as exc:
        return {"result": False, "error": str(exc)}
    except Exception:
        return {"result": False, "error": "Cannot read storage; check database status and access"}


def manage(name, files=None, filegroups=None, default_filegroup=None, allow_remove=False,
           instance_name="MSSQLSERVER", test=True, confirm=False):
    """Return result and ordered changes (plan by default, verified progress on apply).

    Use test=False and confirm=True to write. Removals also require allow_remove=True.
    No shrink, move, emptying or retry is performed.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_storage.manage name=Lab files='{"data":{"growth":"64MB"}}' test=True
    """
    changes = {}
    step = "read catalog"
    try:
        _storage.ident(name)
        if type(test) is not bool or (not test and confirm is not True):
            raise _storage.Refusal("Writes require test=False and confirm=True")
        conn = connect(instance_name, __pillar__, 15, name)
        try:
            args = (files, filegroups, default_filegroup, allow_remove)
            before = _storage.snapshot(conn, name)
            todo = _storage.plan(conn, before, *args)
            if test:
                return {"result": True, "changes": {key: diff for key, diff, _ in todo}}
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
                    guard, params = _storage.write_guard(before, step)
                    cursor.execute(guard + sql, params)
                    while cursor.nextset():
                        pass
                finally:
                    cursor.close()
                after = _storage.snapshot(conn, name)
                _storage.check_step(before, after, step, diff)
                changes[step] = diff
                if _storage.plan(conn, after, *args) != todo[index + 1:]:
                    raise _storage.Refusal(f"Readback mismatch after {step}; inspect storage")
                before = after
            return {"result": True, "changes": changes}
        finally:
            conn.close()
    except _storage.Refusal as exc:
        return {"result": False, "changes": changes, "error": str(exc)}
    except Exception:
        return {"result": False, "changes": changes,
                "error": f"Storage step {step} failed; check DB state, space, permissions and file use"}
