"""Manage SQL Server Database Mail accounts and profiles on the local instance."""

from contextlib import closing

from saltext.mssql.utils import _database_mail as _mail
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_database_mail"


def __virtual__():
    if not is_windows():
        return False, "Database Mail requires a Windows Minion"
    return __virtualname__


def info(name, profile_name, instance_name="MSSQLSERVER"):
    """
    Return account and profile settings without SMTP credentials.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database_mail.info Operations OpsProfile
    """
    try:
        _mail.text(name, "account")
        _mail.text(profile_name, "profile")
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            status = _mail.capabilities(conn)
            current = _mail.snapshot(conn, name, profile_name)
            return {"result": True, **status, **current}
    except Exception as exc:
        return {"result": False, "error": str(exc)}


def _execute(conn, plan):
    # Procedure and argument names come only from the fixed plan builder.
    with closing(conn.cursor()) as cursor:
        for procedure, params in plan.calls:
            arguments = ", ".join(f"@{key} = ?" for key in params)
            cursor.execute(
                f"DECLARE @rc int; EXEC @rc = dbo.sysmail_{procedure}_sp {arguments}; "
                "IF @rc <> 0 THROW 50000, 'Database Mail procedure failed', 1;",
                tuple(params.values()),
            )
            while cursor.nextset():
                pass


def manage(
    name, profile_name, instance_name="MSSQLSERVER", ensure="present",
    email_address=None, mail_server_name=None, display_name=None, reply_to_address=None,
    description=None, tcp_port=None, use_default_credentials=None, enable_ssl=None,
    logging_level=None, allow_drop=False, confirm=False, test=False,
):
    """
    Reconcile an account, its profile and membership in one msdb transaction.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database_mail.manage Ops Alerts email_address=ops@example.org mail_server_name=smtp.example.org test=True
    """
    try:
        _mail.text(name, "account")
        _mail.text(profile_name, "profile")
        if type(test) is not bool or not (test or confirm is True):
            raise ValueError("Use test=True or confirm=True")
        if ensure not in ("present", "absent"):
            raise ValueError("ensure must be present or absent")
        if ensure == "absent" and allow_drop is not True:
            raise ValueError("Removing an account and profile requires allow_drop=True")
        args = (name, profile_name, ensure, email_address, mail_server_name, display_name,
                reply_to_address, description, tcp_port, use_default_credentials, enable_ssl,
                logging_level)
        with closing(connect(instance_name, __pillar__, 15, "msdb")) as conn:
            status = _mail.capabilities(conn)
            if ensure == "present" and not all(status.values()):
                raise ValueError("Enable Database Mail XPs and msdb Service Broker first")
            if not test:
                conn.autocommit = False
            try:
                if not test:
                    with closing(conn.cursor()) as cursor:
                        cursor.execute("SET XACT_ABORT ON; SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
                plan = _mail.plan(_mail.snapshot(conn, name, profile_name), *args)
                if not plan.calls:
                    if not test:
                        conn.rollback()
                    return {"result": True, "changes": {}, "comment": "Database Mail already matches"}
                if test:
                    return {"result": None, "changes": plan.changes, "comment": "Would update Database Mail"}
                _execute(conn, plan)
                if _mail.plan(_mail.snapshot(conn, name, profile_name), *args).calls:
                    raise RuntimeError("Database Mail verification failed")
                conn.commit()
                return {"result": True, "changes": plan.changes, "comment": "Verified Database Mail"}
            except Exception:
                if not test:
                    conn.rollback()
                raise
    except Exception as exc:
        return {"result": False, "changes": {}, "error": str(exc)}
