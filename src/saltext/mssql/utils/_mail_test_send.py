"""Guarded one-shot Database Mail submission."""

import re
from contextlib import closing

from saltext.mssql.utils import _operation
from saltext.mssql.utils import _database_mail as mail


_READY = """
SELECT p.name, (SELECT COUNT(*) FROM sys.service_queues
                WHERE schema_id = SCHEMA_ID(N'dbo')
                  AND name IN (N'ExternalMailQueue', N'InternalMailQueue')
                  AND is_receive_enabled = 1 AND is_enqueue_enabled = 1)
FROM dbo.sysmail_profile AS p
WHERE p.name = ? AND EXISTS (
    SELECT 1 FROM dbo.sysmail_profileaccount AS pa WHERE pa.profile_id = p.profile_id
)
"""


_SEND = """
SET NOCOUNT ON;
DECLARE @rc int, @id int;
EXEC @rc = dbo.sp_send_dbmail @profile_name = ?, @recipients = ?,
    @subject = N'Database Mail test', @body = N'This is a Database Mail test message.',
    @mailitem_id = @id OUTPUT;
SELECT @rc, @id;
"""


def _one(cursor):
    rows = cursor.fetchmany(2)
    if len(rows) != 1 or cursor.nextset():
        raise ValueError("Unexpected Database Mail result")
    return rows[0]


def _mailbox(value):
    if not isinstance(value, str) or len(value) > 254 or value.count("@") != 1:
        return False
    local, domain = value.split("@")
    return (
        len(local) <= 64 and "." in domain
        and all(re.fullmatch(r"[a-zA-Z0-9_+-]+", part) for part in local.split("."))
        and all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                for label in domain.split("."))
    )


def run(connect, pillar, profile, recipient, instance, confirm, test):
    if type(confirm) is not bool or type(test) is not bool or not (test or confirm):
        return _operation.outcome("failed", "Use test=True or confirm=True", stage="validate")
    try:
        mail.text(profile, "profile")
        if not _mailbox(recipient):
            raise ValueError
    except ValueError:
        return _operation.outcome("failed", "Specify a valid profile and one ASCII mailbox", stage="validate")
    error = "Database Mail preflight failed. Check XPs, broker, exact linked profile and queues."
    attempted = False
    try:
        with closing(connect(instance, pillar, 15, "msdb")) as conn:
            status = mail.capabilities(conn)
            if not status["enabled"] or not status["broker"]:
                return _operation.outcome("failed", error, stage="preflight")
            with closing(conn.cursor()) as cursor:
                cursor.execute(_READY, (profile,))
                name, queues = _one(cursor)
                if name != profile or queues != 2:
                    return _operation.outcome("failed", error, stage="preflight")
                cursor.execute("EXEC dbo.sysmail_help_status_sp")
                if tuple(_one(cursor)) != ("STARTED",):
                    return _operation.outcome("failed", error, stage="preflight")
                if test:
                    return _operation.outcome("planned", "Would queue one Database Mail test message",
                                              {"message": {"action": "queue"}})
                attempted = True
                error = "Database Mail submission outcome unknown. Check msdb before any retry."
                cursor.execute(_SEND, (profile, recipient))
                rc, item = _one(cursor)
                if type(rc) is not int or rc != 0 or type(item) is not int or item <= 0:
                    return _operation.outcome("uncertain", error, stage="submit")
                return _operation.outcome("accepted", "Test message queued; delivery not verified",
                                          mailitem_id=item)
    except Exception:
        return _operation.outcome("uncertain" if attempted else "failed", error,
                                  stage="submit" if attempted else "preflight")
