"""Guard explicit ONLINE and OFFLINE transitions on the local Database Engine."""

from contextlib import closing

from saltext.mssql.utils import _database_state as _db
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._database import progress as _progress
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_database_state"


def __virtual__():
    if not is_windows():
        return False, "Database state requires a Windows Minion"
    return __virtualname__


def manage(name, desired, instance_name="MSSQLSERVER", allow_offline=False, confirm=False, test=False):
    """
    Request ONLINE or OFFLINE on an idle standalone user database as sysadmin.
    Require confirm=True to apply and allow_offline=True even to preview OFFLINE.
    Return result, changes and comment: None for a planned change, True for a
    verified change or no-op, False on refusal or unverified outcome.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database_state.manage name=Sales desired=OFFLINE allow_offline=True test=True
        salt-call --local win_mssql_database_state.manage name=Sales desired=ONLINE test=True
    """
    status = _progress(test)
    try:
        _db.validate(name, desired, instance_name, allow_offline, confirm, test)
        with closing(connect(instance_name, __pillar__, 10, "master")) as conn:
            conn.timeout = 30
            before = _db.snapshot(conn, name, instance_name)
            if before["state_desc"] == desired:
                return {**_progress(test, "noop"), "result": True, "changes": {}, "comment": "Database already matches"}
            if before["busy"] != 0:
                raise _db.Refusal("Database has sessions, requests or locks; drain users separately")
            changes = {"state": {"old": before["state_desc"], "new": desired}}
            if test:
                return {**_progress(test, "preview"), "result": None, "changes": changes, "comment": f"Would set {desired}"}
            status.update(phase="write", uncertain=True)
            _db.transition(conn, before, desired)
            status["phase"] = "verify"
            after = _db.snapshot(conn, name, instance_name)
            if (after["state_desc"] != desired or after["database_id"] != before["database_id"]
                    or after["created"] != before["created"]):
                raise _db.Refusal("Readback mismatch")
            return {**_progress(test, "complete"), "result": True, "changes": changes, "comment": f"Verified {desired}"}
    except _db.Refusal as exc:
        message = str(exc)
    except Exception:
        message = "Cannot inspect local database state"
    if status["uncertain"]:
        message = "Transition failed or unconfirmed; verify database identity and state before retrying"
    return {**status, "result": False, "changes": {}, "comment": message}
