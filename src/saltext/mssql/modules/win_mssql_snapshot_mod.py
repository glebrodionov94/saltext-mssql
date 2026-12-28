"""Local SQL Server database snapshots and ALLOW_SNAPSHOT_ISOLATION."""

from contextlib import closing

from saltext.mssql.utils import _snapshot
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._database import failure as _failure, progress as _progress
from saltext.mssql.utils._operation import outcome as _outcome
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_snapshot"


def __virtual__():
    if not is_windows():
        return False, "win_mssql_snapshot requires Windows"
    return __virtualname__


def info(name, instance_name="MSSQLSERVER"):
    """Return result, source metadata, files and native snapshots for a local user database.

    Settings contain enabled only for stable, reproducible isolation.
    Catalog changes during file lookup invalidate the inventory. A successful
    read does not lock the source or authorize a restore.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_snapshot.info name=Lab instance_name=MSSQLSERVER
    """
    return _run(instance_name, name)


def create(name, source, files, instance_name="MSSQLSERVER", test=True, confirm=False):
    """Return result and planned or verified changes; never replace or refresh a snapshot.

    Map each ROWS logical name to a new local .ss file. Writes require test=False
    and confirm=True. Only the exact existing snapshot layout is a no-op.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_snapshot.create name=LabPoint source=Lab files='{"Lab":"D:/SQL/Lab.ss"}' instance_name=MSSQLSERVER test=True
    """
    return _run(instance_name, source, "create", test, confirm, name=name, files=files)


def isolation(name, enabled, instance_name="MSSQLSERVER", test=True, confirm=False):
    """Return result and plan or verified changes for ALLOW_SNAPSHOT_ISOLATION only (not RCSI).

    Writes require test=False and confirm=True. Never disconnect sessions.

    CLI Example:

    .. code-block:: bash

        salt '*' win_mssql_snapshot.isolation name=Lab enabled=True instance_name=MSSQLSERVER test=True
    """
    return _run(instance_name, name, "isolation", test, confirm, enabled=enabled)


def _run(instance, source, action=None, test=True, confirm=False, **args):
    status = _progress(test) if action else {}
    try:
        _snapshot.ident(source)
        if type(test) is not bool or type(confirm) is not bool or (not test and not confirm):
            raise _snapshot.Refusal("Writes require test=False and confirm=True")
        if action == "create":
            _snapshot.ident(args["name"])
            if args["name"].casefold() == source.casefold():
                raise _snapshot.Refusal("Snapshot name must differ from the source")
        if action == "isolation" and type(args["enabled"]) is not bool:
            raise _snapshot.Refusal("enabled must be a boolean")
        with closing(connect(instance, __pillar__, 15, "master")) as conn:
            if conn.autocommit is not True:
                raise _snapshot.Refusal("Snapshot operations require autocommit")
            conn.timeout = 30
            before = _snapshot.inventory(conn, source, args.get("name"))
            if action is None:
                current = before["database"]["snapshot_isolation_state"]
                settings = {}
                if type(current) is int and current in (0, 1):
                    try:
                        _snapshot.plan(before, "isolation", enabled=current == 1)
                    except _snapshot.Refusal:
                        pass
                    else:
                        settings["enabled"] = current == 1
                return {"result": True, "exists": True, "item": {
                    "id": {"name": source}, "scope": {"instance_name": instance},
                    "state": before, "settings": settings,
                }}
            changes, ddl = _snapshot.plan(before, action, **args)
            if changes and not test:
                with closing(conn.cursor()) as cursor:
                    status.update(phase="write", uncertain=True)
                    cursor.execute(ddl)
                    while cursor.nextset():
                        pass
                status["phase"] = "verify"
                after = _snapshot.inventory(conn, source, args.get("name"))
                stable = ("database_id", "create_date", "database_guid", "is_read_committed_snapshot_on")
                if action == "create":
                    stable += ("snapshot_isolation_state",)
                if (any(after["database"][k] != before["database"][k] for k in stable)
                        or (action == "create" and after["files"] != before["files"])
                        or _snapshot.plan(after, action, **args)[0]):
                    raise _snapshot.Refusal("Snapshot readback mismatch; inspect the catalog")
            if not changes:
                return _outcome("noop", "Already in the requested state", **_progress(test, "noop"))
            if test:
                return _outcome("planned", "Snapshot change planned", changes, **_progress(test, "preview"))
        return _outcome("applied", "Snapshot change verified", changes, **_progress(test, "complete"))
    except _snapshot.Refusal as exc:
        message = str(exc)
    except Exception:
        message = "Snapshot operation failed; check rights and catalog before retrying"
    if action is None:
        return {"result": False, "error": message}
    return _failure(status, message)
