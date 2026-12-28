"""Manage a restricted SQL marker or a trusted SQL file on the local minion."""

import re

from saltext.mssql.utils import _operation
from saltext.mssql.utils import _script_marker as _marker

__virtualname__ = "win_mssql_script"


def __virtual__():
    if not any(key in __salt__ for key in ("win_mssql_script.apply", "win_mssql_script.execute_file")):
        return False, "win_mssql_script execution module unavailable"
    return __virtualname__


_ERRORS = {
    "InvalidInput": "Invalid SQL source, syntax, parameters or target",
    "UnsupportedEngine": "Cannot verify a supported local SQL Server engine",
    "ReadError": "Cannot verify the restricted marker count",
    "WriteError": "Write failed. Verify the outcome before retrying",
    "VerificationError": "Statement executed; commit or marker uncertain. Inspect before retrying",
}


def applied(name, database=None, test_sql=None, set_sql=None, test_parameters=None, set_parameters=None,
            instance_name="MSSQLSERVER", timeout=None, statement_timeout=30, confirm=False,
            source=None, run_on_change=False, saltenv="base", encoding="auto", source_hash=None):
    """Preview without writes; a matching marker is a no-op.

    With ``source`` (absolute local path or ``salt://``), parse the trusted file
    in test mode and execute it on apply without a separate confirmation. The
    file defaults to master and a 300-second timeout (restricted mode: 5).
    The private minion cachedir records success by instance, database and name.
    Set ``run_on_change: true`` to reapply when the file SHA-256 changes.
    This is not a database drift check: cache loss or a new identity can replay
    SQL, and restoring a database does not reset a marker. After an uncertain
    outcome, reconcile SQL manually before removing the indicated marker under
    ``cachedir/win_mssql_script``. Protect the cache with minion-only ACLs.

    .. code-block:: yaml

        reports-bootstrap:
          win_mssql_script.applied:
            - source: salt://reports/bootstrap.sql
            - database: Reports

    Supply a restricted count and matching INSERT or one-row UPDATE. Application
    requires literal confirm=True. Recheck the marker after one write, never retry.

    .. code-block:: yaml

        reports-marker:
          win_mssql_script.applied:
            - database: Reports
            - test_sql: 'SELECT COUNT(*) AS value FROM dbo.Markers WHERE id = ?'
            - test_parameters: [7]
            - set_sql: 'INSERT INTO dbo.Markers (id) VALUES (?)'
            - set_parameters: [7]
            - confirm: true
    """
    test = __opts__.get("test", False)
    ret = {"name": name, "result": False, "changes": {},
           "comment": "Require boolean test and confirm=True to apply"}
    if type(test) is not bool or type(confirm) is not bool:
        return ret
    if source is not None:
        if statement_timeout != 30 or any(
                arg is not None for arg in (test_sql, set_sql, test_parameters, set_parameters)):
            ret["comment"] = "Do not combine source with restricted SQL arguments"
            return ret
        return _file(ret, test, run_on_change, source=source, source_hash=source_hash,
                     database="master" if database is None else database,
                     instance_name=instance_name, timeout=300 if timeout is None else timeout,
                     saltenv=saltenv, encoding=encoding)
    if (database is None or test_sql is None or set_sql is None or run_on_change is not False
            or saltenv != "base" or encoding != "auto" or source_hash is not None):
        ret["comment"] = _ERRORS["InvalidInput"]
        return ret
    if timeout is None:
        timeout = 5
    if not test and not confirm:
        return ret
    ret["comment"] = "Script operation failed. Verify the outcome before retrying"
    try:
        report = __salt__["win_mssql_script.apply"](
            database=database, instance_name=instance_name, test_sql=test_sql, set_sql=set_sql,
            test_parameters=test_parameters, set_parameters=set_parameters, timeout=timeout,
            statement_timeout=statement_timeout, test=test, confirm=confirm,
        )
        status = report["status"]
        if status in ("planned", "applied"):
            changes = report["plan" if status == "planned" else "changes"]
            delta = changes["compliant"]
            if (set(changes) != {"compliant"} or not isinstance(delta, dict)
                    or set(delta) != {"old", "new"}
                    or delta["old"] is not False or delta["new"] is not True):
                return ret
            comment = "Marker change planned" if test else "Marker change verified"
        elif status == "noop":
            comment = "Marker already matches"
        elif status in ("failed", "uncertain") and report["changes"] == {}:
            code = report["error"]["code"]
            comment = _ERRORS.get(code, ret["comment"])
            if code == "VerificationError":
                if test or report.get("set_executed") is not True:
                    return ret
                if status == "failed":
                    comment = "Marker verification failed; rollback returned without error"
        else:
            return ret
        return _operation.state(name, dict(report, comment=comment), test)
    except Exception:
        return ret


def _digest(report, test):
    digest, batches = report["sha256"], report["batches"]
    action = {"file": {"action": "execute", "sha256": digest, "batches": batches}}
    if (report["result"] is not True or type(batches) is not int or batches < 1
            or not re.fullmatch("[0-9a-f]{64}", digest)
            or report["status"] != ("planned" if test else "applied")
            or type(report["batches_completed"]) is not int
            or report["batches_completed"] != (0 if test else batches)
            or _operation.state("file", report, test)["changes"] != action):
        raise ValueError("Invalid execution report")
    return digest


def _file(ret, test, run_on_change, **options):
    ret["comment"] = _ERRORS["InvalidInput"]
    identity = (options["instance_name"], options["database"], ret["name"])
    if type(run_on_change) is not bool or not all(
            isinstance(text, str) and text.strip() for text in (*identity, options["source"])):
        return ret
    try:
        ret["comment"] = "Cannot access the private SQL script cache"
        path = _marker.marker_path(__opts__["cachedir"], *identity)
        with _marker.locked(path, test):
            ret["comment"] = f"Invalid or uncertain marker {path.name}. Verify SQL before retrying"
            previous = _marker.read(path)
            ret["comment"] = "SQL file preview failed; check the source, hash and parameters"
            execute = __salt__["win_mssql_script.execute_file"]
            plan = execute(**options, test=True, confirm=False)
            digest = _digest(plan, True)
            if previous and (not run_on_change or previous == digest):
                reply = _operation.outcome("noop", "SQL file already applied for this identity")
                return _operation.state(ret["name"], reply, test)
            changes = {"sha256": {"old": previous, "new": digest},
                       "file": {"action": "execute", "batches": plan["batches"]}}
            if test:
                reply = _operation.outcome("planned", "SQL file execution planned", changes)
                return _operation.state(ret["name"], reply, test)
            ret["comment"] = "Cannot persist the pending SQL file marker"
            _marker.write(path, "uncertain", digest)
            ret["comment"] = f"SQL outcome uncertain. Verify SQL before clearing {path.name}"
            options["source_hash"] = digest
            result = execute(**options, test=False, confirm=True)
            if _digest(result, False) != digest or result["batches"] != plan["batches"]:
                return ret
            _marker.write(path, "applied", digest)
    except Exception:
        return ret
    reply = _operation.outcome("applied", "SQL file applied", changes)
    return _operation.state(ret["name"], reply, test)
