"""Local SQL Server replication Distributor, distribution database and Publisher."""

from contextlib import closing

from saltext.mssql.utils import _operation
from saltext.mssql.utils import _replication as _rep
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils import _connection
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_replication"


def __virtual__():
    if not is_windows():
        return False, "Replication requires a local Windows Minion"
    return __virtualname__


def _failure(exc):
    if not isinstance(exc, _rep.ReplicationError):
        exc = _rep.DiagnosticError(
            _rep.failure_status(exc),
            "Local replication operation failed. Inspect the configuration before retrying",
        )
    if isinstance(exc, _rep.DiagnosticError):
        return {"status": exc.status, "error": str(exc)}
    return {"error": str(exc)}


def info(instance_name="MSSQLSERVER", database="distribution"):
    """
    Return credential-free metadata for the local Distributor.
    Component probe failures return result=False, status and a sanitized error.
    item.settings is populated only for a reusable local Publisher configuration.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_replication.info
    """
    try:
        _rep.validate(database, None, "absent", True)
        with closing(connect(instance_name, __pillar__, 15, "master")) as conn:
            current = _rep.snapshot(conn, _rep.check(conn), database)
            if not current["distributor"]:
                return dict(result=True, exists=False, item=None, metadata=current)
            item = dict(id={}, scope=dict(instance_name=instance_name), state=current, settings={})
            if current["publisher"] and current["trusted"] and not current["shared"]:
                try:
                    directory = _rep.validate(current["database"], current["working_directory"],
                                              "present", False)
                except (ValueError, OSError):
                    pass
                else:
                    item["settings"] = dict(database=current["database"], working_directory=directory)
            return dict(result=True, exists=True, item=item)
    except Exception as exc:
        return {"result": False, **_failure(exc)}


def _secret(profile):
    try:
        value = _connection.pillar_root(__pillar__)["security"]["replication"][profile]["password"]
        if value.startswith("sdb://"):
            value = __salt__["sdb.get"](value)
        value = _connection.resolved_credential(value)
        if len(value.encode("utf-16-le")) > 256:
            raise ValueError
        return value
    except Exception:
        raise _rep.ReplicationError("Check the protected replication password profile") from None


def _execute(conn, action, arguments, password):
    params = dict(arguments)
    if action == "adddistributor" and password is not None:
        params["password"] = password
    # Procedure and argument names come from a fixed planner, values are ODBC parameters.
    bindings = ", ".join(f"@{key} = ?" for key in params)
    try:
        with closing(conn.cursor()) as cursor:
            cursor.execute(
                f"{_rep.WRITE_GUARD} DECLARE @rc int; EXEC @rc = sys.sp_{action} {bindings}; "
                "IF @rc <> 0 THROW 50000, 'Replication procedure failed', 1;",
                tuple(params.values()),
            )
            while cursor.nextset():
                pass
    except Exception as exc:
        raise _rep.DiagnosticError(
            _rep.failure_status(exc),
            f"sp_{action} failed. Inspect local replication metadata before retrying",
        ) from None


def manage(
    instance_name="MSSQLSERVER", database="distribution", working_directory=None,
    admin_link_profile=None, ensure="present", allow_drop=False, confirm=False, test=False,
):
    """
    Reconcile a dedicated local Distributor. Removal drops the distribution database.
    Component probe failures stop both preview and apply with result=False and a
    diagnostic_status. Inspect progress.verified and progress.attempted before retrying.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_replication.manage working_directory=C:/ReplData test=True
    """
    progress = dict(planned=[], attempted=[], completed=[], verified=[])
    completed = progress["completed"]
    confirmed = {}
    stage = "preflight"
    try:
        if not all(isinstance(flag, bool) for flag in (test, confirm, allow_drop)):
            raise _rep.ReplicationError("test, confirm and allow_drop must be booleans")
        if not (test or confirm):
            raise _rep.ReplicationError("Use test=True or confirm=True")
        if ensure == "absent" and (working_directory is not None or admin_link_profile is not None):
            raise _rep.ReplicationError("Do not supply a directory or password profile for removal")
        if admin_link_profile is not None and (
            not isinstance(admin_link_profile, str) or not admin_link_profile
            or admin_link_profile.strip() != admin_link_profile or not admin_link_profile.isprintable()
        ):
            raise _rep.ReplicationError("Specify a replication password profile name")
        _connection._local_server(instance_name)
        path = _rep.validate(database, working_directory, ensure, allow_drop)
        with closing(connect(instance_name, __pillar__, 15, "master")) as conn:
            server = _rep.check(conn)
            current = _rep.snapshot(conn, server, database)
            steps = _rep.plan(current, database, path, ensure)
            if not steps:
                return _operation.outcome("noop", "Local distribution already matches")
            password = None
            if steps[0][0] == "adddistributor" and admin_link_profile is not None:
                password = _secret(admin_link_profile)
            initial = current
            present = ensure == "present"
            target = dict(distributor=present, database=database if present else None,
                          publisher=present, working_directory=path)
            progress.update(identity=dict(instance_name=instance_name, database=database),
                            planned=["sp_" + action for action, _ in steps],
                            delta={key: dict(old=current[key], new=value) for key, value in target.items()
                                   if current[key] != value})
            if test:
                return _operation.outcome("planned", "Would change local distribution",
                                          progress["delta"], progress=progress)
            for index, (action, params) in enumerate(steps):
                # Replication procedures commit independently. Never replay a completed procedure.
                stage = "guard"
                before = _rep.snapshot(conn, server, database)
                if _rep.plan(before, database, path, ensure) != steps[index:] or before != current:
                    raise _rep.ReplicationError("Distribution configuration changed during planning")
                if action in ("adddistpublisher", "changedistpublisher"):
                    _rep.validate(database, path, ensure, allow_drop)
                stage = "apply"
                progress["attempted"].append("sp_" + action)
                _execute(conn, action, params, password)
                password = None
                completed.append("sp_" + action)
                stage = "readback"
                current = _rep.snapshot(conn, server, database)
                if action == "dropdistributiondb" and current["database_collision"]:
                    raise _rep.ReplicationError("A database still occupies the distribution name")
                if action not in ("adddistributiondb", "dropdistributiondb") and any(
                    before[key] != current[key] for key in ("database_id", "database_created")
                ):
                    raise _rep.ReplicationError("Distribution database identity changed")
                if _rep.plan(current, database, path, ensure) != steps[index + 1:]:
                    raise _rep.ReplicationError("Unexpected distribution state after " + completed[-1])
                progress["verified"].append(completed[-1])
                confirmed = {key: dict(old=initial[key], new=current[key]) for key in target
                             if current[key] != initial[key]}
            return _operation.outcome("applied", "Verified local distribution", confirmed,
                                      progress=progress)
    except Exception as exc:
        diagnostic = _failure(exc)
        status = "partial" if confirmed else "uncertain" if progress["attempted"] else "failed"
        return _operation.outcome(status, diagnostic["error"], confirmed, progress=progress,
                                  diagnostic_status=diagnostic.get("status"),
                                  code=diagnostic.get("status") or (
                                      "unknown_outcome" if progress["attempted"] else "preflight_failed"),
                                  stage=stage)


def report(instance_name="MSSQLSERVER"):
    """
    Return local replication metadata and latest agent history, never querying peers.
    Check status and issues for incomplete visibility; result is not agent health.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_replication.report instance_name=MSSQLSERVER
    """
    try:
        with closing(connect(instance_name, __pillar__, 15, "master")) as conn:
            conn.timeout = 15
            return _rep.report(conn)
    except Exception:
        return {"result": False, "status": "unavailable", "error": "Cannot read local replication"}
