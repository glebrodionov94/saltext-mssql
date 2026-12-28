"""Catalog and delta planner for disabled FILE audits only."""

import re
from uuid import UUID

from saltext.mssql.utils import _operation
from saltext.mssql.utils._audit import Refusal, execute
from saltext.mssql.utils._sql import execute_query, quote_identifier

_CATALOG = """
SELECT a.name, a.audit_id, CONVERT(char(36), a.audit_guid) AS guid,
       CAST(SERVERPROPERTY('ProductMajorVersion') AS int) AS major,
       CAST(SERVERPROPERTY('EngineEdition') AS int) AS engine,
       CAST(SERVERPROPERTY('Edition') AS nvarchar(128)) AS edition,
       IS_SRVROLEMEMBER('sysadmin') AS is_admin,
       a.type_desc AS destination, CAST(a.is_state_enabled AS bit) AS enabled,
       s.status_desc AS runtime, f.log_file_path AS target, a.queue_delay,
       a.on_failure_desc AS on_failure, f.max_file_size AS max_size_mb,
       f.max_rollover_files, f.max_files, f.reserve_disk_space, a.predicate
FROM sys.server_audits AS a
LEFT JOIN sys.server_file_audits AS f ON f.audit_id = a.audit_id
LEFT JOIN sys.dm_server_audit_status AS s ON s.audit_id = a.audit_id
WHERE a.name = ?
"""


def read(conn, name):
    rows = execute_query(conn, _CATALOG, (name,))["rows"]
    if len(rows) != 1 or rows[0]["name"] != name:
        raise Refusal("Expected one audit with the exact catalog name")
    row = rows[0]
    row["guid"] = str(UUID(row["guid"]))
    _check(row)
    return row


def _integer(value, minimum, maximum=2147483647):
    return type(value) is int and minimum <= value <= maximum


def _check(row):
    if not _integer(row["audit_id"], 1) or not UUID(row["guid"]).int:
        raise Refusal("Invalid audit identity")
    edition = re.fullmatch(
        r"(Standard|Enterprise|Developer)(?: Edition)?(?:\: Core-based Licensing)?(?: \(64-bit\))?",
        row["edition"],
    )
    if (row["is_admin"] != 1 or not _integer(row["major"], 14, 17) or not edition
            or row["engine"] != (2 if edition[1] == "Standard" else 3)):
        raise Refusal("Requires sysadmin on SQL Server 2017-2025 Standard, Developer or Enterprise")
    if (row["destination"] != "FILE" or row["enabled"] is not False
            or row["runtime"] not in ("NOT_STARTED", None)):
        raise Refusal("Only disabled FILE audits are supported")
    path = row["target"]
    if (not isinstance(path, str) or not re.fullmatch(r"[A-Za-z]:[\/\\][A-Za-z0-9_ .\/\\-]+", path)
            or any(part.endswith((".", " ")) for part in re.split(r"[\\/]", path))):
        raise Refusal("Expected a local audit directory")
    if (row["on_failure"] != "CONTINUE" or row["reserve_disk_space"] is not False
            or row["max_files"] != 0 or not _integer(row["queue_delay"], 1000)
            or not _integer(row["max_size_mb"], 0) or row["max_size_mb"] == 1
            or not _integer(row["max_rollover_files"], 0)):
        raise Refusal("Unsupported audit file, queue or failure policy")
    predicate = row.pop("predicate")
    row["filter_event_id"] = None
    if predicate is not None:
        # Accept only the catalog spelling of our one numeric equality.
        text = predicate.strip()
        if text.startswith("(") and text.endswith(")"):
            text = text[1:-1].strip()
        match = re.fullmatch(
            r"(?:user_defined_event_id|\[user_defined_event_id\])\s*=\s*(?:([0-9]+)|\(([0-9]+)\))",
            text, re.IGNORECASE | re.ASCII,
        )
        if not match or not _integer(int(match[1] or match[2]), 1, 32767):
            raise Refusal("Unsupported audit filter")
        row["filter_event_id"] = int(match[1] or match[2])


def validate(name, guid, queue_delay, max_size_mb, max_rollover_files, on_failure,
             filter_event_id, remove_filter):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,127}", name):
        raise Refusal("Use a simple audit name")
    if not isinstance(guid, str) or str(UUID(guid)) != guid.lower():
        raise Refusal("Specify the audit GUID")
    desired = {}
    for key, value, minimum in (("queue_delay", queue_delay, 1000), ("max_size_mb", max_size_mb, 2),
                                ("max_rollover_files", max_rollover_files, 1)):
        if value is not None:
            if not _integer(value, minimum):
                raise Refusal(f"Invalid {key}")
            desired[key] = value
    if on_failure is not None:
        if on_failure != "CONTINUE":
            raise Refusal("Only ON_FAILURE = CONTINUE is supported")
        desired["on_failure"] = on_failure
    if type(remove_filter) is not bool:
        raise Refusal("remove_filter must be a boolean")
    if remove_filter:
        if filter_event_id is not None or desired:
            raise Refusal("Remove a filter separately")
        desired["filter_event_id"] = None
    if filter_event_id is not None:
        if not _integer(filter_event_id, 1, 32767):
            raise Refusal("Specify a numeric user-defined event ID from 1 to 32767")
        desired["filter_event_id"] = filter_event_id
    if not desired:
        raise Refusal("Specify at least one audit option")
    return desired


def reconcile(conn, name, guid, desired, allow_change, test):
    current = read(conn, name)
    if guid.lower() != current["guid"]:
        raise Refusal("Audit GUID mismatch")
    changes = {key: dict(old=current[key], new=value) for key, value in desired.items()
               if current[key] != value}
    if not changes:
        return _operation.outcome("noop", "Audit options already satisfied")
    if allow_change is not True:
        raise Refusal("Changing audit options requires allow_change=True")
    progress = dict(identity=dict(name=name, guid=current["guid"]), planned=["alter"],
                    attempted=[], completed=[], verified=[], delta=changes)
    if test:
        return _operation.outcome("planned", "Audit options preview", changes, progress=progress)
    sql = f"ALTER SERVER AUDIT {quote_identifier(name)}"
    files = []
    if "max_size_mb" in changes:
        files.append(f"MAXSIZE = {desired['max_size_mb']} MB")
    if "max_rollover_files" in changes:
        files.append(f"MAX_ROLLOVER_FILES = {desired['max_rollover_files']}")
    if files:
        sql += " TO FILE (" + ", ".join(files) + ")"
    if "queue_delay" in changes:
        sql += f" WITH (QUEUE_DELAY = {desired['queue_delay']})"
    if "filter_event_id" in changes:
        event = desired["filter_event_id"]
        sql += " REMOVE WHERE" if event is None else f" WHERE user_defined_event_id = {event}"
    # ALTER addresses the audit by name only, not by the caller's GUID.
    if read(conn, name) != current:
        raise Refusal("Audit identity or options changed before ALTER")
    try:
        progress["attempted"].append("alter")
        execute(conn, sql)
        progress["completed"].append("alter")
        if read(conn, name) == {**current, **desired}:
            progress["verified"].append("alter")
            return _operation.outcome("applied", "Verified disabled FILE audit options", changes, progress=progress)
    except Exception:
        pass
    return _operation.outcome("uncertain", "Audit change or verification failed; inspect before retrying",
                              stage="readback" if progress["completed"] else "apply", progress=progress)
