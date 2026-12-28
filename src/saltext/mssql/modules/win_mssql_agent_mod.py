"""Manage local SQL Server Agent notifications and fail-safe settings."""

from contextlib import closing

from saltext.mssql.utils import _agent_plans as _plans
from saltext.mssql.utils import _operation
from saltext.mssql.utils._agent_plans import _text
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._odbc import ODBCError
from saltext.mssql.utils._platform import is_windows
from saltext.mssql.utils._sql import execute_query

__virtualname__ = "win_mssql_agent"

_CAPABILITIES = """
    SELECT CAST(SERVERPROPERTY('ProductMajorVersion') AS int) AS major,
           CAST(SERVERPROPERTY('EngineEdition') AS int) AS engine,
           (SELECT CAST(value_in_use AS int) FROM sys.configurations
            WHERE name = 'Agent XPs') AS agent_xps
"""
_READ = {
    "operator": """
        SELECT name, email_address, CAST(enabled AS bit) AS enabled
        FROM dbo.sysoperators WITH (HOLDLOCK) WHERE name = ?
    """,
    "alert": """
        SELECT name, ISNULL(message_id, 0) AS message_id, ISNULL(severity, 0) AS severity,
               CAST(enabled AS bit) AS enabled
        FROM dbo.sysalerts WITH (HOLDLOCK) WHERE name = ?
    """,
    "notification": """
        SELECT a.name AS alert_name, o.name AS operator_name, n.notification_method
        FROM (VALUES (1)) AS seed(i)
        LEFT JOIN dbo.sysalerts AS a WITH (HOLDLOCK) ON a.name = ?
        LEFT JOIN dbo.sysoperators AS o WITH (HOLDLOCK) ON o.name = ?
        LEFT JOIN dbo.sysnotifications AS n WITH (HOLDLOCK)
          ON n.alert_id = a.id AND n.operator_id = o.id
    """,
}


def __virtual__():
    if not is_windows():
        return False, "win_mssql_agent requires a Windows Minion"
    return __virtualname__


def _validate(kind, keys, ensure, fields):
    for key, value in keys.items():
        _text(value, key, 128)
    operator = keys["name"] if kind == "operator" else keys.get("operator_name", "")
    if "%" in operator:
        raise _plans.AgentError("Operator names cannot contain %")
    if ensure not in ("info", "present", "absent"):
        raise _plans.AgentError("ensure must be present or absent")
    if ensure != "present" and fields:
        raise _plans.AgentError("Only present accepts resource properties")
    if "enabled" in fields and not isinstance(fields["enabled"], bool):
        raise _plans.AgentError("enabled must be a boolean")
    if kind == "operator" and "email_address" in fields:
        _text(fields["email_address"], "email_address", 100)
    if kind == "alert" and ensure == "present":
        if ("severity" in fields) == ("message_id" in fields):
            raise _plans.AgentError("Specify exactly one of severity or message_id")
        for key, maximum in (("severity", 25), ("message_id", 2147483647)):
            if key not in fields:
                # Explicitly reset the old selector when switching alert type.
                fields[key] = 0
                continue
            value = fields[key]
            if type(value) is not int or not 1 <= value <= maximum:
                raise _plans.AgentError(f"{key} must be an integer from 1 to {maximum}")


def _read(conn, kind, keys):
    rows = execute_query(conn, _READ[kind], tuple(keys.values()))["rows"]
    if len(rows) > 1:
        raise _plans.AgentError(f"Ambiguous SQL Agent {kind} lookup")
    return rows[0] if rows else None


def _plan(kind, current, ensure, fields):
    """Return the managed fields only. None denotes deletion, {} a possible bare create."""
    if kind == "notification":
        old_mask = (current or {}).get("notification_method") or 0
        new_mask = old_mask | 1 if ensure == "present" else old_mask & ~1
        return {"notification_method": new_mask} if new_mask else None
    if kind == "alert" and current and not _selector(current):
        raise _plans.AgentError("Only SQL Server message and severity alerts can be managed")
    return fields if ensure == "present" else None


def _exists(kind, row):
    return row is not None and (kind != "notification" or bool(row["notification_method"]))


def _diff(kind, current, desired):
    exists = _exists(kind, current)
    if desired is None:
        return {kind: {"old": current, "new": None}} if exists else {}
    if not exists:
        return {kind: {"old": None, "new": {"exists": True, **desired}}}
    return {
        key: {"old": current[key], "new": value}
        for key, value in desired.items()
        if current[key] != value
    }


def _check_write(conn, proc, caps):
    if caps["agent_xps"] != 1:
        raise _plans.AgentError("SQL Server Agent XPs must be enabled before changes")
    if proc == "master.dbo.sp_MSsetalertinfo":
        # The fail-safe planner already checked sysadmin and the master procedure.
        return
    row = execute_query(
        conn,
        """SELECT HAS_PERMS_BY_NAME(?, 'OBJECT', 'EXECUTE') AS can_execute,
                  IS_SRVROLEMEMBER('sysadmin') AS is_admin""",
        (proc,),
    )["rows"][0]
    if row["can_execute"] != 1:
        raise _plans.AgentError(f"EXECUTE permission required on msdb.{proc}")
    if proc in ("dbo.sp_update_alert", "dbo.sp_update_notification", "dbo.sp_delete_notification"):
        if row["is_admin"] != 1:
            raise _plans.AgentError(f"sysadmin required for msdb.{proc}")


def _execute(conn, proc, arguments):
    # Procedure and argument names come exclusively from internal constants.
    bindings = ", ".join(f"@{key} = ?" for key in arguments)
    sql = f"""
        SET NOCOUNT ON;
        DECLARE @rc int;
        EXEC @rc = {proc} {bindings};
        IF ISNULL(@rc, 1) <> 0 THROW 50000, 'SQL Agent procedure failed', 1;
    """
    with closing(conn.cursor()) as cursor:
        cursor.execute(sql, tuple(arguments.values()))
        # ODBC can deliver an error after the initial result.
        while cursor.nextset():
            pass


def _rollback(conn, primary, phase):
    try:
        conn.rollback()
    except Exception:
        # Re-raise the original ODBC error so close still recognizes its session.
        if isinstance(primary, ODBCError):
            primary.rollback_uncertain = True
        else:
            message = f"SQL Agent {phase} failed; rollback outcome uncertain"
            raise _RollbackUncertain(message) from None


class _RollbackUncertain(RuntimeError):
    """Safe fallback for a non-ODBC failure during a transaction."""


def _failure(exc, phase, read_only):
    message = "SQL Agent procedure failed; check the target before retrying."
    if isinstance(exc, (_plans.AgentError, _RollbackUncertain)):
        message = str(exc)
    elif isinstance(exc, ODBCError):
        message = "ODBC statement failed"
        if exc.classification == "permission_denied":
            message += " (permission_denied)"
        elif len(exc.args) == 2 and exc.args[0] in ("HYT00", "HYT01", "S1T00", "HY008", "08001"):
            message += f" ({exc.args[0]})"
        if getattr(exc, "rollback_uncertain", False):
            message += "; rollback outcome uncertain"
    if read_only:
        return dict(result=False, error=message)
    uncertain = (phase in ("commit", "registry_write", "registry_verify")
                 or isinstance(exc, _RollbackUncertain) or getattr(exc, "rollback_uncertain", False))
    return _operation.outcome("uncertain" if uncertain else "failed", message,
                              stage=phase, code=f"agent_{phase}")


def _selector(row):
    severity, message = row["severity"], row["message_id"]
    if type(severity) is int and type(message) is int:
        if 1 <= severity <= 25 and message == 0:
            return "severity"
        elif 1 <= message <= 2147483647 and severity == 0:
            return "message_id"
    return None


def _item(kind, row, instance_name):
    settings = None
    if kind == "notification":
        identity = {k: row[k] for k in ("alert_name", "operator_name")}
        observed = {"notification_method": row["notification_method"]}
        settings = {"ensure": "present" if row["notification_method"] & 1 else "absent"}
    else:
        identity = {"name": row["name"]}
        if kind == "alert":
            observed = {k: row[k] for k in ("severity", "message_id", "enabled")}
            key = _selector(row)
            if key and type(row["enabled"]) is bool:
                settings = {key: row[key], "enabled": row["enabled"]}
        elif kind == "operator":
            observed = {k: row[k] for k in ("email_address", "enabled")}
            settings = {k: v for k, v in observed.items() if v is not None and v != ""}
            try:
                _validate(kind, identity, "present", settings)
                if type(row["enabled"]) is not bool:
                    settings = None
            except _plans.AgentError:
                settings = None
        else:
            observed = {"notification_method": row["notification_method"]}
            settings = row["settings"]
    return dict(id=identity, scope=dict(instance_name=instance_name), settings=settings, state=observed)


def _notification(row):
    mask = row["notification_method"]
    pending = [key for key in ("alert", "operator") if row[key + "_name"] is None]
    if mask is not None and (pending or type(mask) is not int or mask < 0):
        raise _plans.AgentError("Inconsistent notification metadata")
    return dict(alert_exists="alert" not in pending, operator_exists="operator" not in pending,
                email_enabled=bool((mask or 0) & 1), pending=pending)


def _capabilities(conn):
    caps = execute_query(conn, _CAPABILITIES)["rows"][0]
    if (caps["major"] or 0) < 11 or caps["engine"] not in (2, 3):
        raise _plans.AgentError("Requires SQL Server 2012+ with Agent support (no Express)")
    return caps


_INFO = object()


def _run(kind, keys, instance_name, ensure=_INFO, *, confirm=False, test=False, **options):
    phase = "validate"
    read_only = ensure is _INFO
    try:
        if ensure is _INFO:
            ensure = "info"
        elif ensure not in ("present", "absent"):
            raise _plans.AgentError("Use a dedicated info function for reads")
        fields = {key: value for key, value in options.items() if value is not None}
        _validate(kind, keys, ensure, fields)
        if type(confirm) is not bool or type(test) is not bool:
            raise _plans.AgentError("test and confirm must be booleans")
        if ensure != "info" and not test and confirm is not True:
            raise _plans.AgentError("Changing SQL Server Agent requires confirm=True")
        phase = "read"
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            caps = _capabilities(conn)
            if not test and ensure != "info":
                # Preserve the resolved names and notification bits through verification.
                conn.autocommit = False
            current = _read(conn, kind, keys)
            meta = _notification(current) if kind == "notification" else {}
            exists = _exists(kind, current)
            if ensure == "info":
                item = _item(kind, current, instance_name) if exists else None
                return dict(result=True, exists=exists, item=item, **meta)
            desired = _plan(kind, current, ensure, fields)
            changes = _diff(kind, current, desired)
            if not changes:
                return _operation.outcome("noop", f"No {kind} changes required", **meta)
            if meta.get("pending") and not test:
                return _operation.outcome("failed", "The SQL Agent alert and operator must both exist",
                                          stage="preflight", code="missing_parent", **meta)
            action = "update" if exists else "add"
            if desired is None:
                action = "delete"
            proc = f"dbo.sp_{action}_{kind}"
            _check_write(conn, proc, caps)
            if test:
                comment = f"Would {action} {kind}"
                if meta.get("pending"):
                    comment += " once both the alert and operator exist"
                return _operation.outcome("planned", comment, changes, **meta)
            phase = "statement"
            try:
                _execute(conn, proc, {**keys, **(desired or {})})
                phase = "verification"
                after = _read(conn, kind, keys)
                if (kind == "notification" and _notification(after)["pending"]) or _diff(kind, after, desired):
                    raise _plans.AgentError(f"SQL Agent {kind} verification failed after {action}")
                phase = "commit"
                conn.commit()
            except Exception as exc:
                _rollback(conn, exc, phase)
                raise
            return _operation.outcome("applied", f"Applied {kind} {action}", changes)
    except Exception as exc:  # Salt execution modules return structured failures.
        return _failure(exc, phase, read_only)


def operator_info(name, instance_name="MSSQLSERVER"):
    """
    Read a local SQL Agent operator.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.operator_info DBA
    """
    return _run("operator", {"name": name}, instance_name)


def manage_operator(
    name,
    instance_name="MSSQLSERVER",
    ensure="present",
    email_address=None,
    enabled=None,
    confirm=False,
    test=False,
):
    """
    Create, update or delete an operator. Omitted properties are preserved.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.manage_operator DBA email_address=dba@example.org test=True
    """
    return _run(
        "operator",
        {"name": name},
        instance_name,
        ensure,
        email_address=email_address,
        enabled=enabled,
        confirm=confirm,
        test=test,
    )


def alert_info(name, instance_name="MSSQLSERVER"):
    """
    Read an alert; settings is null for unsupported selectors.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.alert_info IO825
    """
    return _run("alert", {"name": name}, instance_name)


def manage_alert(
    name,
    instance_name="MSSQLSERVER",
    ensure="present",
    severity=None,
    message_id=None,
    enabled=None,
    confirm=False,
    test=False,
):
    """
    Manage an event alert by severity or message ID. Use neither when deleting.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.manage_alert IO825 message_id=825 test=True
    """
    return _run(
        "alert",
        {"name": name},
        instance_name,
        ensure,
        severity=severity,
        message_id=message_id,
        enabled=enabled,
        confirm=confirm,
        test=test,
    )


def notification_info(alert_name, operator_name, instance_name="MSSQLSERVER"):
    """
    Read the full mask, parent existence, pending parents and email_enabled.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.notification_info IO825 DBA
    """
    keys = {"alert_name": alert_name, "operator_name": operator_name}
    return _run("notification", keys, instance_name)


def manage_email_notification(
    alert_name,
    operator_name,
    instance_name="MSSQLSERVER",
    ensure="present",
    confirm=False,
    test=False,
):
    """
    Manage only the email bit of an alert subscription. Preserve pager and net send.
    A conditional preview lists missing parents under pending.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.manage_email_notification IO825 DBA test=True
    """
    keys = {"alert_name": alert_name, "operator_name": operator_name}
    return _run("notification", keys, instance_name, ensure, confirm=confirm, test=test)


def _resource(planner, instance_name, ensure, confirm=False, test=False, **options):
    kind = planner.__name__
    phase = "validate"
    read_only = ensure is _INFO
    try:
        if ensure is _INFO:
            ensure = "info"
        elif ensure not in ("present", "absent"):
            raise _plans.AgentError("ensure must be present or absent")
        if type(confirm) is not bool or type(test) is not bool:
            raise _plans.AgentError("test and confirm must be booleans")
        if ensure != "info" and not test and confirm is not True:
            raise _plans.AgentError("Changing SQL Server Agent requires confirm=True")
        _plans.validate_failsafe(ensure, **options)
        phase = "read"
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            caps = _capabilities(conn)
            plan = planner(conn, ensure, **options)
            if ensure == "info":
                item = _item(kind, plan.current, instance_name) if plan.current else None
                return dict(result=True, exists=item is not None, item=item)
            if plan.pending and (not test or not plan.changes):
                return _operation.outcome("failed", plan.pending, pending=["operator"],
                                          stage="preflight", code="missing_parent")
            if not plan.changes and not plan.pending:
                return _operation.outcome("noop", f"No {kind} changes required")
            for proc, _ in plan.calls:
                _check_write(conn, proc, caps)
            if test:
                return _operation.outcome("planned", plan.pending or f"Would update SQL Agent {kind}",
                                          plan.changes, pending=["operator"] if plan.pending else [])
            phase = "registry_write"
            for proc, params in plan.calls:
                _execute(conn, proc, params)
            phase = "registry_verify"
            after = planner(conn, ensure, **options)
            # Replanning alone inherits an omitted mask from readback. Verify the
            # original assignment, including the mask preserved on replacement.
            params = plan.calls[0][1]
            expected = (dict(name=params["failsafeoperator"],
                             notification_method=params["notificationmethod"])
                        if ensure == "present" else None)
            if after.changes or after.pending or after.current != expected:
                confirmed = {}
                if expected and after.current and after.current["name"] == expected["name"]:
                    confirmed = {key: delta for key, delta in plan.changes.items()
                                 if key == "exists" or after.current[key] == delta["new"]}
                return _operation.outcome("partial" if confirmed else "uncertain",
                                          "SQL Agent post-write verification failed", confirmed,
                                          stage=phase, code="assignment_mismatch")
            return _operation.outcome("applied", f"Updated SQL Agent {kind}", plan.changes)
    except Exception as exc:
        return _failure(exc, phase, read_only)


def failsafe_info(instance_name="MSSQLSERVER"):
    """
    Read the assignment and mask. settings is null for unsupported masks.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.failsafe_info
    """
    return _resource(
        _plans.failsafe,
        instance_name,
        _INFO,
    )


def manage_failsafe(
    name,
    instance_name="MSSQLSERVER",
    ensure="present",
    notification_method=None,
    allow_replace=False,
    confirm=False,
    test=False,
):
    """
    Manage the named fail-safe assignment. Replacement requires allow_replace=True.
    Only the name and mask are verified, not cached operator addresses.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.manage_failsafe DBA notification_method=NotifyEmail test=True
    """
    return _resource(
        _plans.failsafe,
        instance_name,
        ensure,
        confirm,
        test,
        name=name,
        notification_method=notification_method,
        allow_replace=allow_replace,
    )


def operator_list(instance_name="MSSQLSERVER"):
    """
    Return local SQL Agent operators in ``items``, ordered by name and ID.

    Each entry has the same name, email_address and enabled fields as
    ``operator_info``. Requires SELECT on msdb.dbo.sysoperators and SQL Server
    2012+ with Agent support. Agent XPs need not be enabled. An empty list
    means the read succeeded; permission or query failures return result=False.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.operator_list instance_name=MSSQLSERVER
    """
    try:
        _text(instance_name, "instance_name", 16)
    except ValueError:
        return {"result": False, "error": "Invalid instance_name"}
    try:
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            _capabilities(conn)
            sql = """
                SELECT name, email_address, CAST(enabled AS bit) AS enabled
                FROM dbo.sysoperators ORDER BY name, id
            """
            operators = execute_query(conn, sql)["rows"]
        return dict(result=True, items=[_item("operator", row, instance_name) for row in operators])
    except Exception:
        return {
            "result": False,
            "error": "Agent operator inventory unavailable; check msdb SELECT permissions",
        }


def alert_list(instance_name="MSSQLSERVER"):
    """
    Return local SQL Agent alerts in ``items``, ordered by name and ID.

    Each entry has the ``alert_info`` fields: name, message_id, severity and
    enabled, plus settings (null for unsupported selectors). Requires SQL Server 2012+ with Agent support and SELECT on
    msdb.dbo.sysalerts. An empty list means no rows; a failed read returns
    ``result=False`` without inventory. No message text or commands are read.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent.alert_list instance_name=MSSQLSERVER
    """
    sql = """
        SELECT name, ISNULL(message_id, 0) AS message_id, ISNULL(severity, 0) AS severity,
               CAST(enabled AS bit) AS enabled
        FROM dbo.sysalerts ORDER BY name, id
    """
    try:
        _text(instance_name, "instance_name", 16)
    except ValueError:
        return {"result": False, "error": "Invalid instance_name"}
    try:
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            _capabilities(conn)
            alerts = [_item("alert", row, instance_name) for row in execute_query(conn, sql)["rows"]]
        return dict(result=True, items=alerts)
    except Exception:
        return {"result": False, "error": "Cannot read Agent alerts; check msdb SELECT permissions"}
