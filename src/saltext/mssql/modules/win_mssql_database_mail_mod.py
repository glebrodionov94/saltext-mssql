"""Manage SQL Server Database Mail accounts and profiles on the local instance."""

from contextlib import closing

from saltext.mssql.utils import _database_mail as _mail
from saltext.mssql.utils import _operation
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._platform import is_windows

__virtualname__ = "win_mssql_database_mail"


def __virtual__():
    if not is_windows():
        return False, "Database Mail requires a Windows Minion"
    return __virtualname__


def _error(exc):
    if isinstance(exc, _mail.MailError):
        return str(exc)
    return "Database Mail operation failed. Check the target before retrying."


def info(name, profile_name, instance_name="MSSQLSERVER"):
    """
    Return account and profile settings without SMTP credentials.

    ``item.settings`` is reusable for a linked pair without external credentials,
    otherwise null. It excludes grants and global logging. Both objects
    missing returns exists=False and item=None; survivors remain visible.
    ``sequence_number`` is null without a link. ``public_profile`` and
    ``default_profile`` describe the direct public grant only; ``private_grants``
    reports other principals without naming them. Reads are not atomic.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database_mail.info name=Ops profile_name=Alerts
    """
    try:
        _mail.text(name, "account")
        _mail.text(profile_name, "profile")
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            status = _mail.capabilities(conn)
            current = _mail.snapshot(conn, name, profile_name, access_requested=True)
            pid = current["profile_id"]
            grants = current["grants"]
            public = (
                "account", "profile", "external_credentials", "linked", "other_accounts",
                "other_profiles", "granted", "next_sequence", "logging_level",
            )
            if not current["account"] and not current["profile"]:
                return dict(result=True, exists=False, item=None, **status)
            settings = _mail.settings(current["account"], current["external_credentials"],
                                      current["profile"]) if current["linked"] else None
            observed = {**status,
                    "sequence_number": current["associations"].get((current["account_id"], pid)),
                    "public_profile": (pid, 0) in grants,
                    "default_profile": grants.get((pid, 0), False),
                    "private_grants": any(p == pid and principal != 0 for p, principal in grants),
                    **{key: current[key] for key in public}}
            return dict(result=True, exists=True, item=dict(
                id=dict(name=name, profile_name=profile_name), scope=dict(instance_name=instance_name),
                settings=settings, state=observed))
    except Exception as exc:
        return {"result": False, "error": _error(exc)}


def _execute(conn, plan, username, password):
    # Procedure and argument names come only from the fixed plan builder.
    with closing(conn.cursor()) as cursor:
        for procedure, params in plan.calls:
            if username is not None and procedure in ("add_account", "update_account"):
                params = dict(params, username=username, password=password)
            arguments = ", ".join(f"@{key} = ?" for key in params)
            cursor.execute(
                f"DECLARE @rc int; EXEC @rc = dbo.sysmail_{procedure}_sp {arguments}; "
                "IF @rc <> 0 THROW 50000, 'Database Mail procedure failed', 1;",
                tuple(params.values()),
            )
            while cursor.nextset():
                pass


def manage(
    name, profile_name, settings=None, instance_name="MSSQLSERVER", ensure="present",
    allow_drop=False, confirm=False, test=False,
    username=None, password=None, update_password=False,
):
    """
    Reconcile an account, its profile and membership in one msdb transaction.

    Preview returns status=planned with a plan or noop. Apply
    requires confirm=True. Removal also requires allow_drop=True and a
    private, dedicated pair. Failures return result=False and empty changes;
    check the target after a provider failure before retrying.

    The settings mapping requires email_address and mail_server_name.
    Use account_description and profile_description independently, or description
    for both. Rotation reports planned or submitted, never password equality.

    Supply username and password together only via protected inputs, never
    on the command line. SSL is required. Set update_password=True for a
    deliberate write on every apply; passwords cannot be verified. Opt in
    with public_profile=True before requesting default_profile=True.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database_mail.manage name=Ops profile_name=Alerts settings='{"email_address":"ops@example.org","mail_server_name":"smtp.example.org"}' test=True
    """
    stage = "validate"
    try:
        _mail.text(name, "account")
        _mail.text(profile_name, "profile")
        if type(confirm) is not bool or type(allow_drop) is not bool:
            raise _mail.MailError("confirm and allow_drop must be booleans")
        if type(test) is not bool or not (test or confirm is True):
            raise _mail.MailError("Use test=True or confirm=True")
        if ensure not in ("present", "absent"):
            raise _mail.MailError("ensure must be present or absent")
        if ensure == "absent" and allow_drop is not True:
            raise _mail.MailError("Removing an account and profile requires allow_drop=True")
        fields = ("email_address", "mail_server_name", "display_name", "reply_to_address",
                  "description", "tcp_port", "use_default_credentials", "enable_ssl",
                  "logging_level", "public_profile", "default_profile", "account_description",
                  "profile_description")
        if ensure == "absent":
            if settings is not None:
                raise _mail.MailError("Removal does not accept settings")
            settings = {}
        if (not isinstance(settings, dict) or settings.keys() - set(fields)
                or any(value is None for value in settings.values())):
            raise _mail.MailError("Expected known, non-null Database Mail settings")
        (email_address, mail_server_name, display_name, reply_to_address, description,
         tcp_port, use_default_credentials, enable_ssl, logging_level, public_profile,
         default_profile, account_description, profile_description) = map(settings.get, fields)
        _mail.validate_auth(ensure, username, password, update_password, use_default_credentials)
        _mail.access.validate(ensure, public_profile, default_profile, _mail.MailError)
        access = public_profile is True
        if description is not None:
            if account_description is not None or profile_description is not None:
                raise _mail.MailError("Do not combine shared and individual descriptions")
            account_description = profile_description = description
        args = (name, profile_name, ensure, email_address, mail_server_name, display_name,
                reply_to_address, account_description, tcp_port, use_default_credentials, enable_ssl,
                logging_level)
        _mail.validate_settings(*args[2:], profile_description)
        stage = "read"
        with closing(connect(instance_name, __pillar__, 15, "msdb")) as conn:
            status = _mail.capabilities(conn)
            if ensure == "present" and not all(status.values()):
                raise _mail.MailError("Enable Database Mail XPs and msdb Service Broker first")
            if not test:
                conn.autocommit = False
            try:
                if not test:
                    with closing(conn.cursor()) as cursor:
                        cursor.execute("SET XACT_ABORT ON; SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
                before = _mail.snapshot(conn, name, profile_name, username=username, access_requested=access)
                plan = _mail.plan(before, *args, authenticated=username is not None,
                                  update_password=update_password, public_profile=public_profile,
                                  default_profile=default_profile, profile_description=profile_description)
                if not plan.calls:
                    if not test:
                        conn.rollback()
                    return _operation.outcome("noop", "Database Mail already matches")
                if test:
                    return _operation.outcome("planned", "Would update Database Mail", plan.delta())
                stage = "write"
                _execute(conn, plan, username, password)
                stage = "verify"
                after = _mail.snapshot(conn, name, profile_name, previous=before,
                                       username=username, access_requested=access)
                if not _mail.verified(before, after, plan.changes):
                    raise _mail.MailError("Database Mail verification failed")
                stage = "commit"
                conn.commit()
                rotation = {"password_rotation": "submitted"} if "password_rotation" in plan.changes else {}
                return _operation.outcome("applied", "Verified Database Mail settings", plan.delta(), **rotation)
            except Exception:
                if not test:
                    try:
                        conn.rollback()
                    except Exception:
                        stage = "rollback"
                        raise
                raise
    except Exception as exc:
        status = "uncertain" if stage in ("commit", "rollback") else "failed"
        return _operation.outcome(status, _error(exc), stage=stage, code=f"mail_{stage}")


def _inventory_account(row):
    if type(row["port"]) is not int or not 1 <= row["port"] <= 65535:
        raise ValueError("Invalid SMTP port")
    if not row["name"] or not row["servername"] or not row["email_address"]:
        raise ValueError("Incomplete account")
    account = {
        "account_id": _mail._id(row, "account"),
        "name": row["name"],
        "email_address": row["email_address"],
        "display_name": row["display_name"],
        "replyto_address": row["replyto_address"],
        "description": row["description"] or "",
        "mailserver_name": row["servername"],
        "port": row["port"],
        "enable_ssl": _mail._bit(row["enable_ssl"]),
        "use_default_credentials": _mail._bit(row["use_default_credentials"]),
        "username_present": row["username"] not in (None, ""),
    }
    account["external_credentials"] = account["username_present"]
    account["settings"] = _mail.settings(account, account["external_credentials"])
    return account


def _inventory(conn, instance_name):
    status = _mail.capabilities(conn)
    accounts = [_inventory_account(row) for row in _mail._rows(
        conn, "EXEC dbo.sysmail_help_account_sp", "account_id", "name", "email_address",
        "display_name", "replyto_address", "description", "servername", "port", "enable_ssl",
        "use_default_credentials", "username",
    )]
    account_ids = {row["account_id"] for row in accounts}
    if len(account_ids) != len(accounts):
        raise ValueError("Duplicate account")
    profiles = {}
    for row in _mail._rows(conn, "EXEC dbo.sysmail_help_profile_sp", "profile_id", "name",
                           "description"):
        pid = _mail._id(row, "profile")
        if pid in profiles or not row["name"]:
            raise ValueError("Duplicate or incomplete profile")
        profiles[pid] = dict(profile_id=pid, name=row["name"], description=row["description"] or "",
                             settings={"profile_description": row["description"] or ""},
                             granted=False, public=False, public_default=False)
    links = {}
    for row in _mail._rows(conn, "EXEC dbo.sysmail_help_profileaccount_sp", "profile_id",
                           "account_id", "sequence_number"):
        pid = _mail._id(row, "profile")
        aid = _mail._id(row, "account")
        sequence = row["sequence_number"]
        if pid not in profiles or aid not in account_ids or (pid, aid) in links:
            raise ValueError("Inconsistent mail link")
        if type(sequence) is not int:
            raise ValueError("Missing sequence number")
        links[pid, aid] = dict(profile_id=pid, account_id=aid, sequence_number=sequence)
    grants = {}
    for row in _mail._rows(conn, "EXEC dbo.sysmail_help_principalprofile_sp", "profile_id",
                           "principal_id", "is_default"):
        pid = _mail._id(row, "profile")
        principal = row["principal_id"]
        if type(principal) is not int or principal < 0 or (pid, principal) in grants:
            raise ValueError("Invalid profile grant")
        default = _mail._bit(row["is_default"])
        profiles[pid]["granted"] = True
        if principal == 0:  # Database Mail's public principal.
            profiles[pid].update(public=True, public_default=default)
        grants[pid, principal] = dict(profile_id=pid, principal_id=principal, is_default=default)
    by_id = {account["account_id"]: account for account in accounts}
    items = []
    for (pid, aid), link in links.items():
        account, profile = by_id[aid], profiles[pid]
        items.append(dict(
            id=dict(name=account["name"], profile_name=profile["name"]),
            scope=dict(instance_name=instance_name),
            settings=_mail.settings(account, account["external_credentials"], profile),
            state=dict(link, external_credentials=account["external_credentials"], linked=True,
                       public_profile=profile["public"], default_profile=profile["public_default"]),
        ))
    return dict(result=True, **status, items=items, relationships=dict(
        accounts=accounts, profiles=[*profiles.values()], links=[*links.values()], grants=[*grants.values()]))


def list(instance_name="MSSQLSERVER"):
    """Return Database Mail configuration without sending or reading mail.

    Success returns ``result=True``, effective Database Mail XPs (``enabled``),
    msdb Service Broker (``broker``), linked ``items`` and ``relationships``: ``accounts``, ``profiles``, delivery
    ``links`` (with sequence_number) and direct ``grants`` keyed by numeric IDs.
    Account and profile settings use manage argument names. SMTP logins expose
    presence only (``username_present`` and ``external_credentials``). Profiles report
    ``granted``, ``public`` and ``public_default``; effective access is not inferred.

    Requires sysadmin and SQL Server 2012 or later with Database Mail support.
    Reads are not atomic. Insufficient visibility, inconsistent references or
    provider failures return ``result=False`` and ``error`` without partial data.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database_mail.list instance_name=MSSQLSERVER
    """
    try:
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            return _inventory(conn, instance_name)
    except Exception:
        return {"result": False, "error": "Cannot read Database Mail inventory. "
                "Check sysadmin access and msdb metadata."}


def history(instance_name="MSSQLSERVER", hours=24, limit=100, status=None):
    """Return recent Database Mail item metadata, newest request first.

    Requires sysadmin on SQL Server 2012+ with Database Mail support. Use
    integer hours (1-168), limit (1-500) and optionally sent, unsent, retrying
    or failed as status. Times are server-local ISO timestamps.

    Success returns result=True, visibility=all (all users' retained items),
    items and truncated (more matches than limit). No message content is
    queried. A sent status does not establish delivery to the recipient.
    Failure returns result=False and a safe error without partial items.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database_mail.history hours=12 limit=50 status=failed
    """
    from saltext.mssql.utils import _mail_history

    try:
        _mail_history.validate(instance_name, hours, limit, status)
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            conn.timeout = 10
            _mail.capabilities(conn)
            return _mail_history.read(conn, hours, limit, status)
    except Exception:
        return {"result": False, "error": "Cannot read Database Mail history. "
                "Check arguments, sysadmin access and msdb metadata."}


def queue(instance_name="MSSQLSERVER"):
    """Return Database Mail status and the mail and status queues in msdb.

    ``enabled`` reports Database Mail XPs and ``broker`` reports msdb Service
    Broker. If either is off, ``status`` and ``queues`` are None (not sampled).
    Otherwise ``status`` is STARTED or STOPPED and each queue has a monitor
    ``state`` and message ``length``. These separate reads do not prove delivery.
    Requires sysadmin. Unavailable or incomplete data returns ``result=False``.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database_mail.queue instance_name=MSSQLSERVER
    """
    try:
        with closing(connect(instance_name, __pillar__, 10, "msdb")) as conn:
            flags = _mail.capabilities(conn)
            if not flags["enabled"] or not flags["broker"]:
                return dict(result=True, **flags, status=None, queues=None)
            (row,) = _mail._rows(conn, "EXEC dbo.sysmail_help_status_sp", "status")
            status = row["status"]
            if status not in ("STARTED", "STOPPED"):
                raise ValueError("Invalid Database Mail status")
            queues = {}
            for item in _mail._rows(conn, "SET NOCOUNT ON; EXEC dbo.sysmail_help_queue_sp",
                                    "queue_type", "length", "state"):
                kind, length, state = item["queue_type"], item["length"], item["state"]
                if kind in queues or type(length) is not int or length < 0:
                    raise ValueError("Duplicate queue or invalid length")
                if state not in ("INACTIVE", "NOTIFIED", "RECEIVES_OCCURRING"):
                    raise ValueError("Invalid queue monitor state")
                queues[kind] = {"length": length, "state": state}
            if set(queues) != {"mail", "status"}:
                raise ValueError("Unexpected Database Mail queues")
            return dict(result=True, **flags, status=status, queues=queues)
    except Exception:
        return {"result": False, "error": "Cannot read Database Mail queues. "
                "Check sysadmin access and msdb metadata."}


def send_test(profile_name, recipient, instance_name="MSSQLSERVER", confirm=False, test=False):
    """Queue one fixed Database Mail test message, not a delivery check.

    Requires sysadmin, enabled XPs and msdb Service Broker, an exact linked
    profile, running queues and one plain ASCII mailbox. Preview (test=True)
    returns status=planned without sending. Each confirmed call queues a new
    message and returns result=True and mailitem_id on acceptance. Failures
    return result=False and error. Inspect msdb before repeating an uncertain
    request. Protect the recipient in Salt job arguments and history.

    CLI Example:

    .. code-block:: bash

        salt-call --local win_mssql_database_mail.send_test profile_name=Alerts recipient=ops@example.org test=True
    """
    from saltext.mssql.utils import _mail_test_send

    return _mail_test_send.run(connect, __pillar__, profile_name, recipient, instance_name, confirm, test)
