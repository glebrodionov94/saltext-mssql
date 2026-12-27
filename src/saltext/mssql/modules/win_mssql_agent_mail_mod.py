"""Configure SQL Server Agent's association with a Database Mail profile."""

from contextlib import closing

from saltext.mssql.utils import _agent_mail as _mail
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_agent_mail"


def __virtual__():
    if not is_windows():
        return False, "SQL Server Agent mail requires a Windows Minion"
    return __virtualname__


def _error(exc):
    if isinstance(exc, _mail.MailError):
        return str(exc)
    return "Agent mail operation failed. Check the target before retrying."


def info(instance_name="MSSQLSERVER"):
    """
    Return configured Agent mail settings and profile existence, not delivery status.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent_mail.info instance_name=MSSQLSERVER
    """
    try:
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            _mail.capabilities(conn)
            row = _mail.snapshot(conn)
            return {"result": True, "enabled": row["enabled"], "profile_name": row["profile_name"],
                    "profile_exists": row["active_id"] is not None,
                    "save_in_sent_folder": row["save_in_sent_folder"]}
    except Exception as exc:
        return {"result": False, "error": _error(exc)}


def _write(conn, changes, before):
    parameters = {"enabled": "use_databasemail", "profile_name": "databasemail_profile",
                  "save_in_sent_folder": "email_save_in_sent_folder"}
    args = []
    values = []
    sql = "DECLARE @rc int; "
    if before["requested_id"] is not None:
        sql += ("IF NOT EXISTS (SELECT 1 FROM dbo.sysmail_profile WHERE profile_id = ? AND name = ?) "
                "THROW 50000, 'Database Mail profile changed', 1; ")
        values.extend((before["requested_id"], before["canonical"]))
    for key, param in parameters.items():
        if key in changes:
            args.append(f"@{param} = ?")
            value = changes[key]["new"]
            values.append((value or "") if key == "profile_name" else int(value))
    sql += ("EXEC @rc = msdb.dbo.sp_set_sqlagent_properties " + ", ".join(args)
            + "; IF @rc <> 0 THROW 50000, 'Agent mail update failed', 1;")
    with closing(conn.cursor()) as cursor:
        cursor.execute(sql, tuple(values))
        while cursor.nextset():
            pass


def manage(enabled, profile_name=None, instance_name="MSSQLSERVER", save_in_sent_folder=None,
           confirm=False, test=False):
    """
    Select an existing Database Mail profile or clear the Agent association.

    Use test=True for a preview (result=None on drift) or confirm=True for a
    verified update. A match returns True without writes. Omit profile_name
    when disabling. Omit save_in_sent_folder to preserve that Agent property.
    Changes require a separately scheduled SQL Server Agent restart.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent_mail.manage enabled=True profile_name=Ops test=True
    """
    attempted = False
    try:
        _mail.validate(enabled, profile_name, save_in_sent_folder, confirm, test)
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            status = _mail.capabilities(conn)
            if enabled and not (status["enabled"] and status["broker"]):
                raise _mail.MailError("Enable Database Mail XPs and msdb Service Broker first")
            before = _mail.snapshot(conn, profile_name)
            target, changes = _mail.plan(before, enabled, save_in_sent_folder)
            if not changes:
                return {"result": True, "changes": {}, "restart_required": False,
                        "comment": "Configured Agent mail settings already match"}
            if test:
                return {"result": None, "changes": changes, "restart_required": True,
                        "comment": "Would update mail settings; restart SQL Server Agent after apply"}
            attempted = True
            _write(conn, changes, before)
            _mail.verify(before, _mail.snapshot(conn, profile_name), target)
            return {"result": True, "changes": changes, "restart_required": True,
                    "comment": "Verified configured mail settings. Restart SQL Server Agent separately"}
    except Exception as exc:
        error = _error(exc)
        if attempted:
            error += " Changes may be partial; inspect settings before restarting SQL Server Agent."
        return {"result": False, "changes": {}, "error": error, "restart_required": attempted}


def disable(instance_name="MSSQLSERVER", confirm=False, test=False):
    """
    Clear the Agent association without deleting the profile or restarting Agent.

    Return the manage result. Preview with test=True; apply with confirm=True.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_agent_mail.disable instance_name=MSSQLSERVER test=True
    """
    return manage(False, instance_name=instance_name, confirm=confirm, test=test)
