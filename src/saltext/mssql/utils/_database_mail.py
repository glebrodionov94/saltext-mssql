"""Database Mail snapshots and plans. All SQL parameters are bound by the caller."""

import re
from dataclasses import dataclass
from dataclasses import field

from saltext.mssql.utils._sql import execute_query

_LEVELS = {"normal": "1", "extended": "2", "verbose": "3"}


def text(value, label, size=128):
    if (not isinstance(value, str) or not value.strip() or value != value.strip()
            or re.search(r"[\x00-\x1f]", value) or len(value.encode("utf-16-le")) > 2 * size):
        raise ValueError(f"Invalid {label}, expected 1 to {size} characters")
    return value


def _address(value):
    if not re.fullmatch(r"[^@\s,;<>]+@[^@\s,;<>]+", text(value, "email address")):
        raise ValueError("Specify a single email address")
    return value


def _rows(conn, query):
    data = execute_query(conn, query)["rows"]
    return [{key.lower(): value for key, value in row.items()} for row in data]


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
        raise ValueError("Requires SQL Server 2012 or later with Database Mail support")
    if rows[0]["is_admin"] != 1:
        raise PermissionError("Managing Database Mail requires sysadmin")
    if not rows[0]["provider"]:
        raise ValueError("Database Mail procedures are unavailable in msdb")
    return {"enabled": bool(rows[0]["enabled"]), "broker": bool(rows[0]["broker"])}


def _lookup(rows, name):
    matches = [row for row in rows if row["name"].casefold() == name.casefold()]
    if len(matches) > 1 or (matches and matches[0]["name"] != name):
        raise ValueError("Use the exact, unambiguous spelling of the existing mail object")
    return matches[0] if matches else None


def snapshot(conn, name, profile_name):
    account = _lookup(_rows(conn, "EXEC dbo.sysmail_help_account_sp"), name)
    profile = _lookup(_rows(conn, "EXEC dbo.sysmail_help_profile_sp"), profile_name)
    links = _rows(conn, "EXEC dbo.sysmail_help_profileaccount_sp")
    levels = _rows(conn, "EXEC dbo.sysmail_help_configure_sp")
    level = next(row["paramvalue"] for row in levels if row["paramname"] == "LoggingLevel")
    account_id = account["account_id"] if account else None
    profile_id = profile["profile_id"] if profile else None
    members = [row for row in links if row["profile_id"] == profile_id]
    principals = _rows(conn, "EXEC dbo.sysmail_help_principalprofile_sp") if profile else []
    return {
        "account": None if not account else {
            "email_address": account["email_address"],
            "display_name": account["display_name"],
            "replyto_address": account["replyto_address"],
            "description": account["description"] or "",
            "mailserver_name": account["servername"],
            "port": account["port"],
            "enable_ssl": bool(account["enable_ssl"]),
            "use_default_credentials": bool(account["use_default_credentials"]),
        },
        "external_credentials": bool(account and account["username"]),
        "profile": {"description": profile["description"] or ""} if profile else None,
        "linked": any(row["account_id"] == account_id for row in members),
        "other_accounts": any(row["account_id"] != account_id for row in members),
        "other_profiles": any(row["account_id"] == account_id and row["profile_id"] != profile_id
                              for row in links),
        "granted": any(row["profile_id"] == profile_id for row in principals),
        "next_sequence": max((row["sequence_number"] for row in members), default=0) + 1,
        "logging_level": next(k for k, v in _LEVELS.items() if v == str(level)),
    }


@dataclass
class Plan:
    changes: dict = field(default_factory=dict)
    calls: list = field(default_factory=list)

    def add(self, field_name, old, new, procedure, **params):
        if old != new:
            self.changes[field_name] = {"old": old, "new": new}
            self.calls.append((procedure, params))


def plan(current, name, profile_name, ensure, email_address, mail_server_name, display_name,
         reply_to_address, description, tcp_port, use_default_credentials, enable_ssl, logging_level):
    result = Plan()
    account, profile = current["account"], current["profile"]
    link = {"account_name": name, "profile_name": profile_name}
    if current["external_credentials"]:
        raise ValueError("Existing SMTP username/password accounts are outside the managed scope")
    if ensure == "absent":
        if current["other_profiles"] or current["other_accounts"] or current["granted"]:
            raise ValueError("Refusing to delete shared mail objects or a profile with principals")
        if not current["linked"] and (account or profile):
            raise ValueError("Refusing to delete unrelated or unlinked mail objects")
        if current["linked"]:
            result.add("linked", True, False, "delete_profileaccount", **link)
            result.add("profile", profile, None, "delete_profile", profile_name=profile_name)
            result.add("account", account, None, "delete_account", account_name=name)
        return result

    if description is not None and description != "":
        text(description, "description", 256)
    if tcp_port is not None and (type(tcp_port) is not int or not 1 <= tcp_port <= 65535):
        raise ValueError("tcp_port must be an integer from 1 to 65535")
    for value in (use_default_credentials, enable_ssl):
        if value is not None and type(value) is not bool:
            raise ValueError("Authentication and TLS switches must be booleans")
    if not re.fullmatch(r"[a-zA-Z0-9_.:-]+", text(mail_server_name, "mail_server_name")):
        raise ValueError("Invalid SMTP host")
    wanted = dict(account) if account else {
        "display_name": email_address, "replyto_address": email_address,
        "description": "", "port": 25, "use_default_credentials": False, "enable_ssl": True,
    }
    wanted.update(email_address=_address(email_address), mailserver_name=mail_server_name)
    optional = dict(port=tcp_port, enable_ssl=enable_ssl,
                    use_default_credentials=use_default_credentials, description=description)
    if display_name is not None:
        optional["display_name"] = text(display_name, "display_name")
    if reply_to_address is not None:
        optional["replyto_address"] = _address(reply_to_address)
    wanted.update({key: value for key, value in optional.items() if value is not None})
    if account != wanted and current["other_profiles"]:
        raise ValueError("Refusing to change an account used by another profile")
    result.add("account", account, wanted, "update_account" if account else "add_account",
               account_name=name, **wanted)
    desired_profile = {"description": description if description is not None
                       else (profile or {}).get("description", "")}
    result.add("profile", profile, desired_profile, "update_profile" if profile else "add_profile",
               profile_name=profile_name, **desired_profile)
    result.add("linked", current["linked"], True, "add_profileaccount",
               sequence_number=current["next_sequence"], **link)
    if logging_level is not None:
        level = str(logging_level).lower()
        if level not in _LEVELS:
            raise ValueError("logging_level must be Normal, Extended or Verbose")
        result.add("logging_level", current["logging_level"], level, "configure",
                   parameter_name="LoggingLevel", parameter_value=_LEVELS[level])
    return result
