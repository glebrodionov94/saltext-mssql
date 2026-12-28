"""Database Mail snapshots and plans. All SQL parameters are bound by the caller."""

import re
import unicodedata
from dataclasses import dataclass
from dataclasses import field

from saltext.mssql.utils import _database_mail_access as access
from saltext.mssql.utils._sql import execute_query

_LEVELS = {"normal": "1", "extended": "2", "verbose": "3"}


class MailError(ValueError):
    """Operator-safe Database Mail diagnostic."""


def text(value, label, size=128):
    if (not isinstance(value, str) or not value.strip() or value != value.strip()
            or re.search(r"[\x00-\x1f]", value) or len(value.encode("utf-16-le")) > 2 * size):
        raise MailError(f"Invalid {label}, expected 1 to {size} characters")
    return value


def _address(value):
    if not re.fullmatch(r"[^@\s,;<>]+@[^@\s,;<>]+", text(value, "email address")):
        raise MailError("Specify a single email address")
    return value


def _rows(conn, query, *required):
    result = execute_query(conn, query)
    columns = [key.lower() for key in result["columns"]]
    if not set(required).issubset(columns) or len(columns) != len(set(columns)):
        raise MailError("Missing or ambiguous Database Mail result columns")
    data = result["rows"]
    return [{key.lower(): value for key, value in row.items()} for row in data]


def _bit(value):
    if type(value) not in (bool, int) or value not in (0, 1):
        raise MailError("Invalid Database Mail flag metadata")
    return bool(value)


def capabilities(conn):
    rows = _rows(
        conn,
        """SELECT CAST(SERVERPROPERTY('ProductMajorVersion') AS int) AS major,
                  CAST(SERVERPROPERTY('EngineEdition') AS int) AS engine,
                  IS_SRVROLEMEMBER('sysadmin') AS is_admin,
                  (SELECT CAST(value_in_use AS int) FROM sys.configurations
                   WHERE name = N'Database Mail XPs') AS enabled,
                  (SELECT is_broker_enabled FROM sys.databases WHERE name = N'msdb') AS broker,
                  OBJECT_ID(N'dbo.sysmail_help_account_sp', N'P') AS provider""",
    )
    if len(rows) != 1 or (rows[0]["major"] or 0) < 11 or rows[0]["engine"] not in (2, 3):
        raise MailError("Requires SQL Server 2012 or later with Database Mail support")
    if not _bit(rows[0]["is_admin"]):
        raise MailError("Managing Database Mail requires sysadmin")
    if not rows[0]["provider"]:
        raise MailError("Database Mail procedures are unavailable in msdb")
    return {"enabled": _bit(rows[0]["enabled"]), "broker": _bit(rows[0]["broker"])}


def _name_key(value):
    # Conservative collision screen, not a substitute for the msdb collation.
    folded = unicodedata.normalize("NFKD", value.strip().casefold())
    return "".join(c for c in folded if unicodedata.category(c) not in ("Mn", "Cf"))


def _id(row, kind):
    value = row[f"{kind}_id"]
    if type(value) is not int or value <= 0:
        raise MailError("Invalid Database Mail ownership metadata")
    return value


def _check_reference(row, kind, expected_id, name):
    actual_id = _id(row, kind)
    key = f"{kind}_name"
    if key in row:
        actual = row[key]
        if (actual_id == expected_id and actual != name) or (
            actual_id != expected_id and _name_key(actual) == _name_key(name)
        ):
            raise MailError("Inconsistent Database Mail ownership metadata")


def _lookup(rows, name, kind, previous_id):
    if previous_id is not None and any(
        _id(row, kind) == previous_id and row["name"] != name for row in rows
    ):
        raise MailError("Database Mail verification failed: object renamed")
    if len({_id(row, kind) for row in rows}) != len(rows):
        raise MailError("Duplicate Database Mail object ID")
    key = _name_key(name)
    matches = [row for row in rows if _name_key(row["name"]) == key]
    if len(matches) > 1 or (matches and matches[0]["name"] != name):
        raise MailError("Use the exact, unambiguous spelling of the existing mail object")
    return matches[0] if matches else None


def validate_auth(ensure, username, password, update_password, use_default_credentials):
    if type(update_password) is not bool:
        raise MailError("update_password must be a boolean")
    if username is None and password is None and not update_password:
        return
    if ensure != "present" or use_default_credentials is True:
        raise MailError("SMTP authentication requires present and no default credentials")
    text(username, "SMTP username")
    if (not isinstance(password, str) or not password.strip() or "\x00" in password
            or len(password.encode("utf-16-le")) > 256):
        raise MailError("Invalid SMTP password")


def snapshot(conn, name, profile_name, previous=None, username=None, access_requested=False):
    previous = previous or {}
    accounts = _rows(conn, "EXEC dbo.sysmail_help_account_sp", "account_id", "name", "username")
    profiles = _rows(conn, "EXEC dbo.sysmail_help_profile_sp", "profile_id", "name")
    account = _lookup(accounts, name, "account", previous.get("account_id"))
    profile = _lookup(profiles, profile_name, "profile", previous.get("profile_id"))
    links = _rows(conn, "EXEC dbo.sysmail_help_profileaccount_sp",
                  "account_id", "profile_id", "sequence_number")
    levels = _rows(conn, "EXEC dbo.sysmail_help_configure_sp", "paramname", "paramvalue")
    values = [str(row["paramvalue"]) for row in levels if row["paramname"] == "LoggingLevel"]
    if len(values) != 1 or values[0] not in _LEVELS.values():
        raise MailError("Missing or ambiguous Database Mail logging level")
    account_id = account["account_id"] if account else None
    profile_id = profile["profile_id"] if profile else None
    account_ids = {row["account_id"] for row in accounts}
    profile_ids = {row["profile_id"] for row in profiles}
    for row in links:
        if (row["account_id"] not in account_ids or row["profile_id"] not in profile_ids
                or type(row["sequence_number"]) is not int):
            raise MailError("Inconsistent Database Mail association")
        _check_reference(row, "account", account_id, name)
        _check_reference(row, "profile", profile_id, profile_name)
    associations = {
        (row["account_id"], row["profile_id"]): row["sequence_number"] for row in links
    }
    if len(associations) != len(links):
        raise MailError("Duplicate Database Mail association")
    members = [row for row in links if row["profile_id"] == profile_id]
    principals = []
    if profile or access_requested:
        required = ("principal_id", "principal_name", "is_default") if access_requested else ()
        principals = _rows(conn, "EXEC dbo.sysmail_help_principalprofile_sp", "profile_id", *required)
    for row in principals:
        _check_reference(row, "profile", profile_id, profile_name)
    return {
        "grants": access.grants(principals, profiles, _bit, MailError) if access_requested else None,
        "associations": associations,
        "account_id": account_id,
        "profile_id": profile_id,
        "account": None if not account else {
            "email_address": account["email_address"],
            "display_name": account["display_name"],
            "replyto_address": account["replyto_address"],
            "description": account["description"] or "",
            "mailserver_name": account["servername"],
            "port": account["port"],
            "enable_ssl": _bit(account["enable_ssl"]),
            "use_default_credentials": _bit(account["use_default_credentials"]),
        },
        "user_matches": username is not None and bool(account) and account["username"] == username,
        "external_credentials": account is not None and account["username"] not in (None, ""),
        "profile": {"description": profile["description"] or ""} if profile else None,
        "linked": any(row["account_id"] == account_id for row in members),
        "other_accounts": any(row["account_id"] != account_id for row in members),
        "other_profiles": any(row["account_id"] == account_id and row["profile_id"] != profile_id
                              for row in links),
        "granted": any(row["profile_id"] == profile_id for row in principals),
        "next_sequence": max((row["sequence_number"] for row in members), default=0) + 1,
        "logging_level": next(k for k, v in _LEVELS.items() if v == values[0]),
    }


def verified(before, after, changes):
    """Verify against the original plan, not defaults inherited from readback."""
    for key in ("account_id", "profile_id"):
        if before[key] is not None and after[key] not in (None, before[key]):
            return False
    for key in ("account", "profile", "linked", "logging_level", "external_credentials",
                "granted", "other_accounts", "other_profiles"):
        expected = changes[key]["new"] if key in changes else before[key]
        if expected != after[key]:
            return False
    if after["external_credentials"] and not after["user_matches"]:
        return False
    if before["grants"] is not None:
        expected = before["grants"].copy()
        if "default_profile" in changes:
            expected[after["profile_id"], 0] = changes["default_profile"]["new"]
        if expected != after["grants"]:
            return False
    expected_links = before["associations"].copy()
    if "linked" in changes:
        if changes["linked"]["new"]:
            expected_links[after["account_id"], after["profile_id"]] = before["next_sequence"]
        else:
            del expected_links[before["account_id"], before["profile_id"]]
    return expected_links == after["associations"]


@dataclass
class Plan:
    changes: dict = field(default_factory=dict)
    calls: list = field(default_factory=list)

    def delta(self):
        """Keep procedure parameter names internal to planning and verification."""
        aliases = {"port": "tcp_port", "mailserver_name": "mail_server_name",
                   "replyto_address": "reply_to_address"}
        public = self.changes.copy()
        for kind in ("account", "profile"):
            if kind in public:
                public[kind] = {
                    side: None if row is None else {
                        (f"{kind}_description" if key == "description" else aliases.get(key, key)): value
                        for key, value in row.items()
                    } for side, row in self.changes[kind].items()
                }
        return public

    def add(self, field_name, old, new, procedure, **params):
        if old != new:
            self.changes[field_name] = {"old": old, "new": new}
            self.calls.append((procedure, params))


def validate_settings(ensure, email_address, mail_server_name, display_name, reply_to_address,
                      description, tcp_port, use_default_credentials, enable_ssl, logging_level,
                      profile_description):
    if ensure == "absent":
        if any(value is not None for value in (
                email_address, mail_server_name, display_name, reply_to_address, description,
                tcp_port, use_default_credentials, enable_ssl, logging_level, profile_description)):
            raise MailError("Removal does not accept mail settings")
        return
    if profile_description not in (None, ""):
        text(profile_description, "profile description", 256)
    if logging_level is not None and (
            not isinstance(logging_level, str) or logging_level.lower() not in _LEVELS):
        raise MailError("logging_level must be Normal, Extended or Verbose")
    _address(email_address)
    if display_name is not None:
        text(display_name, "display_name")
    if reply_to_address is not None:
        _address(reply_to_address)
    if description is not None and description != "":
        text(description, "description", 256)
    if tcp_port is not None and (type(tcp_port) is not int or not 1 <= tcp_port <= 65535):
        raise MailError("tcp_port must be an integer from 1 to 65535")
    for value in (use_default_credentials, enable_ssl):
        if value is not None and type(value) is not bool:
            raise MailError("Authentication and TLS switches must be booleans")
    if not re.fullmatch(r"[a-zA-Z0-9_.:-]+", text(mail_server_name, "mail_server_name")):
        raise MailError("Invalid SMTP host")


def settings(account, external, profile=None):
    """Project only values the caller can submit without supplying secrets."""
    if external or not account:
        return None
    result = dict(email_address=account["email_address"], mail_server_name=account["mailserver_name"],
                  display_name=account["display_name"], reply_to_address=account["replyto_address"],
                  tcp_port=account["port"], enable_ssl=account["enable_ssl"],
                  use_default_credentials=account["use_default_credentials"],
                  account_description=account["description"])
    if profile:
        result["profile_description"] = profile["description"]
    try:
        validate_settings("present", result["email_address"], result["mail_server_name"],
                          result["display_name"], result["reply_to_address"], result["account_description"],
                          result["tcp_port"], result["use_default_credentials"], result["enable_ssl"],
                          None, result.get("profile_description"))
    except MailError:
        return None
    return {key: value for key, value in result.items() if value is not None}


def plan(current, name, profile_name, ensure, email_address, mail_server_name, display_name,
         reply_to_address, description, tcp_port, use_default_credentials, enable_ssl, logging_level,
         authenticated=False, update_password=False, public_profile=None, default_profile=None,
         profile_description=None):
    result = Plan()
    account, profile = current["account"], current["profile"]
    grant = access.reconcile(current, public_profile, default_profile, MailError)
    # Do not resolve existing identities again under the server collation.
    account_ref = {"account_id": current["account_id"]} if account else {"account_name": name}
    profile_ref = {"profile_id": current["profile_id"]} if profile else {"profile_name": profile_name}
    if authenticated:
        if current["other_accounts"] or current["other_profiles"] or (current["granted"] and not public_profile):
            raise MailError("SMTP authentication requires a dedicated pair")
        if account or profile:
            if not current["linked"] or not current["user_matches"] or account["use_default_credentials"]:
                raise MailError("Refusing to adopt a different SMTP identity or unlinked objects")
        else:
            result.changes["external_credentials"] = {"old": False, "new": True}
    elif current["external_credentials"]:
        raise MailError("Stored SMTP credentials require explicit authentication; removal is refused")
    if ensure == "absent":
        if current["other_profiles"] or current["other_accounts"] or current["granted"]:
            raise MailError("Refusing to delete shared mail objects or a profile with principals")
        if not current["linked"] and (account or profile):
            raise MailError("Refusing to delete unrelated or unlinked mail objects")
        if current["linked"]:
            account_id, profile_id = current["account_id"], current["profile_id"]
            result.add("linked", True, False, "delete_profileaccount",
                       account_id=account_id, profile_id=profile_id)
            result.add("profile", profile, None, "delete_profile", profile_id=profile_id)
            result.add("account", account, None, "delete_account", account_id=account_id)
        return result

    wanted = dict(account) if account else {
        "display_name": email_address, "replyto_address": email_address,
        "description": "", "port": 25, "use_default_credentials": False, "enable_ssl": True,
    }
    wanted.update(email_address=email_address, mailserver_name=mail_server_name)
    optional = dict(port=tcp_port, enable_ssl=enable_ssl,
                    use_default_credentials=use_default_credentials, description=description,
                    display_name=display_name, replyto_address=reply_to_address)
    wanted.update({key: value for key, value in optional.items() if value is not None})
    if authenticated:
        if not wanted["enable_ssl"]:
            raise MailError("Authenticated SMTP requires enable_ssl=True")
        if account and account["mailserver_name"] != mail_server_name:
            raise MailError("Refusing to redirect stored SMTP credentials")
        if account and wanted != account and not update_password:
            raise MailError("Authenticated account changes require explicit update_password=True")
        if account and update_password:
            result.changes["password_rotation"] = {"action": "rotate"}
            if wanted == account:
                result.calls.append(("update_account", dict(account_ref, **wanted)))
    result.add("account", account, wanted, "update_account" if account else "add_account",
               **account_ref, **wanted)
    desired_profile = {"description": profile_description if profile_description is not None
                       else (profile or {}).get("description", "")}
    result.add("profile", profile, desired_profile, "update_profile" if profile else "add_profile",
               **profile_ref, **desired_profile)
    result.add("linked", current["linked"], True, "add_profileaccount",
               sequence_number=current["next_sequence"], **account_ref, **profile_ref)
    if result.calls and current["other_profiles"]:
        raise MailError("Refusing to change a pair whose account is used by another profile")
    if result.calls and current["granted"] and not public_profile:
        raise MailError("Refusing to change mail settings for a profile with principals")
    if "profile" in result.changes and current["other_accounts"]:
        raise MailError("Refusing to change the description of a profile with other accounts")
    if grant is not None:
        procedure = "update_principalprofile" if current["granted"] else "add_principalprofile"
        if not current["granted"]:
            result.changes["granted"] = {"old": False, "new": True}
        result.add("default_profile", False if current["granted"] else None, grant, procedure,
                   **profile_ref, principal_name="public", is_default=grant)
    if logging_level is not None:
        level = logging_level.lower()
        result.add("logging_level", current["logging_level"], level, "configure",
                   parameter_name="LoggingLevel", parameter_value=_LEVELS[level])
    return result
