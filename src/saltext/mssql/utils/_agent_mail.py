"""Read configured Agent mail settings, not the running service's cached values."""

from saltext.mssql.utils._database_mail import MailError
from saltext.mssql.utils._database_mail import capabilities
from saltext.mssql.utils._database_mail import text
from saltext.mssql.utils._sql import execute_query

# SMO JobServer reads these instance-specific values separately. The legacy
# email_profile returned by sp_get_sqlagent_properties is NOT Database Mail.
_READ = r"""
SET NOCOUNT ON;
DECLARE @enabled int, @profile nvarchar(255), @requested sysname = ?, @rc int;
EXEC @rc = master.dbo.xp_instance_regread N'HKEY_LOCAL_MACHINE',
    N'SOFTWARE\Microsoft\MSSQLServer\SQLServerAgent', N'UseDatabaseMail',
    @param = @enabled OUTPUT, @no_output = N'no_output';
IF @rc NOT IN (0, 2) THROW 50000, 'Agent mail type unavailable', 1;
EXEC @rc = master.dbo.xp_instance_regread N'HKEY_LOCAL_MACHINE',
    N'SOFTWARE\Microsoft\MSSQLServer\SQLServerAgent', N'DatabaseMailProfile',
    @param = @profile OUTPUT, @no_output = N'no_output';
IF @rc NOT IN (0, 2) THROW 50000, 'Agent mail profile unavailable', 1;
SELECT ISNULL(@enabled, 0) AS enabled, NULLIF(@profile, N'') AS profile_name,
       a.profile_id AS active_id, r.profile_id AS requested_id, r.name AS canonical
FROM (VALUES (1)) AS seed(n)
LEFT JOIN dbo.sysmail_profile AS a ON a.name = @profile
LEFT JOIN dbo.sysmail_profile AS r ON r.name = @requested;
"""


def _one(result, fields):
    columns = [key.lower() for key in result["columns"]]
    if (len(result["rows"]) != 1 or len(set(columns)) != len(columns)
            or not fields.issubset(columns)):
        raise MailError("Missing or ambiguous Agent mail properties")
    return {k.lower(): v for k, v in result["rows"][0].items() if k.lower() in fields}


def _flag(value):
    if type(value) not in (int, bool) or value not in (0, 1):
        raise MailError("Invalid Agent mail property")
    return bool(value)


def snapshot(conn, requested=None):
    """Resolve both names under msdb collation; never expose other Agent settings."""
    row = _one(execute_query(conn, _READ, (requested,)),
               {"enabled", "profile_name", "active_id", "requested_id", "canonical"})
    for key in ("active_id", "requested_id"):
        value = row[key]
        if value is not None and (type(value) is not int or value <= 0):
            raise MailError("Invalid Agent profile identity")
    if row["profile_name"] is not None:
        text(row["profile_name"], "Agent profile")
    elif row["active_id"] is not None:
        raise MailError("Inconsistent Agent profile metadata")
    if requested is not None:
        if row["requested_id"] is None:
            raise MailError("Database Mail profile not found")
        text(row["canonical"], "Database Mail profile")
    props = _one(execute_query(conn, "EXEC msdb.dbo.sp_get_sqlagent_properties"),
                 {"email_save_in_sent_folder"})
    row["enabled"] = _flag(row["enabled"])
    row["save_in_sent_folder"] = _flag(props["email_save_in_sent_folder"])
    return row


def validate(enabled, profile_name, save, confirm, test):
    if any(type(value) is not bool for value in (enabled, confirm, test)):
        raise MailError("enabled, confirm and test must be booleans")
    if not (test or confirm):
        raise MailError("Use test=True or confirm=True")
    if save is not None and type(save) is not bool:
        raise MailError("save_in_sent_folder must be a boolean")
    if enabled:
        text(profile_name, "Database Mail profile")
    elif profile_name is not None:
        raise MailError("Omit profile_name when disabling Agent mail")


def plan(before, enabled, save):
    target = {"enabled": enabled, "profile_name": None,
              "save_in_sent_folder": before["save_in_sent_folder"] if save is None else save}
    if enabled:
        target["profile_name"] = (before["profile_name"]
                                  if before["active_id"] == before["requested_id"]
                                  else before["canonical"])
    changes = {key: {"old": before[key], "new": value} for key, value in target.items()
               if before[key] != value}
    return target, changes


def verify(before, after, target):
    if (any(after[key] != value for key, value in target.items())
            or after["active_id"] != before["requested_id"]
            or after["requested_id"] != before["requested_id"]):
        raise MailError("Agent mail verification failed")
