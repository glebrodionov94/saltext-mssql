"""Internal native restore planning; never round numeric(25,0) LSNs to floats."""

import platform
import re
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from saltext.mssql.utils import _connection, _storage
from saltext.mssql.utils._discovery import s3_capability
from saltext.mssql.utils._sql import quote_identifier


class Refusal(Exception):
    """Safe, static diagnostic for an unsupported or unverifiable operation."""


def require(condition, message):
    if not condition:
        raise Refusal(message)


def _literal(value):
    return "N'" + value.replace("'", "''") + "'"


def _query(conn, sql, args=()):
    # Keep raw Decimal and datetime values, and surface deferred ODBC errors.
    with closing(conn.cursor()) as cursor:
        cursor.execute(sql, args)
        rows = None
        while True:
            if cursor.description:
                require(rows is None, "Unexpected additional result set")
                columns = [field[0] for field in cursor.description]
                require(len({name.casefold() for name in columns}) == len(columns),
                        "Ambiguous native result columns")
                rows = [dict(zip(columns, row, strict=True)) for row in cursor]
            if not cursor.nextset():
                return rows or []


def _move_sql(move):
    return "".join(f", MOVE {_literal(key)} TO {_literal(path)}" for key, path in move.items())


def _path(value):
    require(isinstance(value, str) and len(value.encode("utf-16le")) <= 518
            and re.fullmatch(r"[A-Za-z]:[\\/].+", value), "Expected drive-qualified local path")
    path = value.replace("/", "\\")
    for part in path[3:].split("\\"):
        require(part and not part.endswith((".", " ")) and not re.search(r'[<>:"|?*~\x00-\x1f]', part)
                and not re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:LPT|COM)[0-9¹²³]",
                                     part.split(".")[0].rstrip(), re.I), "Unsafe Windows path")
    return path


def s3_root(value):
    require(isinstance(value, str) and len(value) <= 128 and value.count("/") == 3,
            "Expected S3 endpoint and bucket")
    _url(value + "/key")


def _url(value):
    match = re.fullmatch(r"s3://([A-Za-z0-9.-]+)(?::([0-9]{1,5}))?/"
                         r"([a-z0-9][a-z0-9.-]{1,61}[a-z0-9])/([A-Za-z0-9._/-]+)", value)
    require(match and len(value) <= 259, "Invalid native S3 URL")
    host, port, bucket, key = match.groups()
    require(all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", part)
                for part in host.split(".")) and (not port or 1 <= int(port) <= 65535)
            and ".." not in bucket and not {"", ".", ".."}.intersection(key.split("/")),
            "Invalid native S3 URL")
    return value


def _name(value):
    return (isinstance(value, str) and value and value == value.strip()
            and len(value.encode("utf-16le")) <= 256 and value.isprintable())


def validate_connection(instance, timeout):
    try:
        _connection._local_server(instance)
    except ValueError:
        raise Refusal("Invalid local instance") from None
    require(type(timeout) is int and 0 < timeout <= 86400, "Expected a bounded timeout")


def device(path, position):
    require(type(position) is int and 1 <= position <= 32767 and isinstance(path, str),
            "Invalid backup source or position")
    url = path.startswith("s3://")
    if url:
        require(position == 1, "A native URL must contain one backup set")
    path = _url(path) if url else _path(path)
    return dict(source=path, position=position, url=url)


def inputs(name, source, media, move, instance, timeout):
    validate_connection(instance, timeout)
    for database in (name, source):
        require(_name(database) and database.casefold() not in {"master", "model", "msdb", "tempdb"},
                "Expected a user database")
    require(name.casefold() != source.casefold(), "Specify a new target name")
    require(isinstance(move, dict) and move and all(_name(key) for key in move), "Invalid MOVE map")
    paths = {key: _path(value) for key, value in move.items()}
    targets = {value.casefold() for value in paths.values()}
    require(len(targets) == len(move) == len({key.casefold() for key in move}), "Duplicate MOVE")
    require(isinstance(media, list) and media, "Expected ordered media")
    devices = []
    for item in media:
        require(isinstance(item, dict) and set(item) == {"source", "position"},
                "Expected source and position")
        entry = device(item["source"], item["position"])
        require(entry["source"].casefold() not in targets, "MOVE collides with media")
        devices.append(entry)
    return devices, paths


def vacant_probe(probe):
    flags = ("file_exists", "file_is_a_directory", "parent_directory_exists")
    return (type(probe["used"]) is int
            and all(type(probe[key]) in (bool, int) for key in flags)
            and probe["file_exists"] == probe["file_is_a_directory"] == probe["used"] == 0
            and probe["parent_directory_exists"] == 1)


def _vacant(conn, name, move):
    target, = _query(conn, "SELECT DB_ID(?) AS target_id", (name,))
    require(target["target_id"] is None, "Target database already exists")
    for path in move.values():
        try:
            _storage.check_destination(path)
        except _storage.Refusal as exc:
            raise Refusal("Occupied or unsafe local MOVE path") from exc
        probe, = _query(conn, """
            SELECT file_exists, file_is_a_directory, parent_directory_exists,
                   (SELECT COUNT(*) FROM sys.master_files
                    WHERE UPPER(REPLACE(physical_name, '/', '\\')) = UPPER(?)) AS used
            FROM sys.dm_os_file_exists(?)
        """, (path, path))
        require(vacant_probe(probe), "Unavailable MOVE path")


def _layout(files, move, full):
    layout = {}
    targets = {value.casefold() for value in move.values()}
    for file in files:
        row = {key.lower(): value for key, value in file.items()}
        key = row["logicalname"]
        require(key in move and key not in layout and row["type"] in ("D", "L")
                and (not full or row["ispresent"] is True),
                "Unsupported file or incomplete MOVE map")
        # FILELISTONLY can report numeric zero instead of NULL for an active file.
        drop_lsn = row["droplsn"]
        require(drop_lsn is None or (type(drop_lsn) is int and drop_lsn == 0)
                or (type(drop_lsn) is Decimal and drop_lsn.is_zero()),
                "Dropped file or invalid DropLSN")
        require(_path(row["physicalname"]).casefold() not in targets, "MOVE reuses source file")
        require(type(row["fileid"]) is int and row["fileid"] > 0, "Invalid file ID")
        layout[key] = (row["type"], row["fileid"], _guid(row["uniqueid"]))
    require(len({v[1] for v in layout.values()}) == len({v[2] for v in layout.values()})
            == len(layout), "Ambiguous file identity")
    require(set(layout) == set(move) and {v[0] for v in layout.values()} == {"D", "L"},
            "Expected a complete data and log file map")
    return layout


def _from(item):
    return ("FROM URL = " if item["url"] else "FROM DISK = ") + _literal(item["source"])


def _options(item):
    if item["url"]:
        return " WITH CHECKSUM, STOP_ON_ERROR"
    return f" WITH FILE = {item['position']}, CHECKSUM, STOP_ON_ERROR"


def _file_rows(conn, item):
    return _query(conn, "RESTORE FILELISTONLY " + _from(item) + _options(item))


def _require_s3(info):
    require(s3_capability(info)["s3_backup_supported"] is True, "Native S3 unavailable")


def file_inventory(conn, item):
    """Project a single read-only result; do not expose arbitrary driver columns."""
    if item["url"]:
        _require_s3(_server(conn))
        _header(conn, item)  # FROM URL omits FILE, so prove this is a single set.
    files = []
    for record in _file_rows(conn, item):
        row = {key.lower(): value for key, value in record.items()}
        _path(row["physicalname"])  # Only disclose plain Windows paths, never signed URLs.
        size = row["size"]
        require(_name(row["logicalname"]) and row["type"] in ("D", "L", "S", "F")
                and type(row["fileid"]) is int and row["fileid"] > 0
                and type(size) in (int, Decimal) and 0 <= size == int(size)
                and type(row["ispresent"]) is bool, "Invalid backup file metadata")
        files.append(dict(logical_name=row["logicalname"], physical_name=row["physicalname"],
                          type=row["type"], file_id=row["fileid"], size_bytes=int(size),
                          is_present=row["ispresent"]))
    require(files, "No backup files found")
    return files


def _header(conn, item, *, single=False):
    rows = _query(conn, "RESTORE HEADERONLY " + _from(item))
    require(not item["url"] or len(rows) == 1, "Ambiguous S3 media")
    require(not single or len(rows) == 1, "Expected one backup set; specify position on disk")
    selected = [row for row in rows if type(row["Position"]) is int
                and row["Position"] == item["position"]]
    require(len(selected) == 1, "Missing or ambiguous media position")
    return selected[0]


def _guid(value):
    parsed = UUID(str(value))
    require(parsed.int, "Missing GUID")
    return str(parsed)


def _lsn(value):
    require(type(value) in (int, Decimal) and 0 < value == int(value), "Invalid LSN")
    return int(value)


def stop_time(value):
    if value is None:
        return None
    require(isinstance(value, str) and re.fullmatch(r"[0-9]{4}-\d\d-\d\dT\d\d:\d\d:\d\d", value),
            "STOPAT requires local YYYY-MM-DDTHH:MM:SS")
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise Refusal("STOPAT requires a valid local date and time") from None


def _time_evidence(number, row):
    # Never echo arbitrary header strings or driver objects in the report.
    major = row.get("SoftwareVersionMajor")
    finish = row.get("BackupFinishDate")
    marker = row.get("LastValidRestoreTime")
    bulk = row.get("HasBulkLoggedData")
    return dict(step=number, source_major=major if type(major) is int else None,
                has_time_zone=bool(_name(row.get("TimeZone"))),
                backup_finish=finish.isoformat() if isinstance(finish, datetime) else None,
                last_valid_restore_time=marker.isoformat() if isinstance(marker, datetime) else None,
                has_bulk_logged_data=bulk if type(bulk) is bool else None)


def _log_marker(row, stop, previous, final):
    require(row.get("HasBulkLoggedData") is False, "STOPAT requires HasBulkLoggedData=false")
    current = row.get("LastValidRestoreTime")
    require(isinstance(current, datetime), "Missing or invalid LastValidRestoreTime")
    require(current <= row["BackupFinishDate"], "LastValidRestoreTime after backup finish")
    require(previous is None or previous <= current, "LastValidRestoreTime decreased")
    if final:
        require(current > stop, "Final LastValidRestoreTime must be strictly later than STOPAT")
    else:
        require(current <= stop, "LastValidRestoreTime crossed STOPAT before the final log")
    return current


def _validate_chain(headers, source, stop, major, report):
    full = headers[0]
    seen = set()
    end = finish = valid_until = None
    has_logs = False
    for index, row in enumerate(headers):
        if "stop_at_report" in report:
            report["step"] = index + 1
        kind = row["BackupType"]
        require(type(kind) is int and (kind == 1 if not index else
                kind == 2 or (index == 1 and kind == 5)), "Expected full, optional diff, then logs")
        require(type(row["SoftwareVersionMajor"]) is int and 14 <= row["SoftwareVersionMajor"] <= major
                and row["HasBackupChecksums"] is True
                and row["IsDamaged"] is False and row["IsSnapshot"] is False
                and row["HasIncompleteMetaData"] is False, "Unsupported or unsafe backup set")
        require(row["DatabaseName"] == source and all(
            _guid(row[key]) == _guid(full[key]) for key in ("FamilyGUID", "BindingID")
        ), "Source database identity mismatch")
        require(_guid(row["FirstRecoveryForkID"]) == _guid(row["RecoveryForkID"])
                == _guid(full["RecoveryForkID"])
                and row["ForkPointLSN"] is None, "Recovery fork mismatch")
        if headers[-1]["BackupType"] == 2:
            require(row["RecoveryModel"] == "FULL", "Log chains require FULL recovery")
        if stop:
            require(row["SoftwareVersionMajor"] >= 16,
                    "STOPAT evidence requires SQL Server 2022 or newer backup sets")
            require(_name(row.get("TimeZone")), "Missing or invalid TimeZone for STOPAT")
            require(row["TimeZone"] == full["TimeZone"], "TimeZone mismatch for STOPAT")
        backup_id = _guid(row["BackupSetGUID"])
        require(backup_id not in seen, "Repeated backup set")
        seen.add(backup_id)
        first, last = _lsn(row["FirstLSN"]), _lsn(row["LastLSN"])
        require(first < last and (end is None or end < last), "Non-advancing LSN range")
        require(row["BackupStartDate"] <= row["BackupFinishDate"] and
                (not finish or finish <= row["BackupFinishDate"]), "Invalid backup chronology")
        finish = row["BackupFinishDate"]
        if kind in (1, 5):
            require(first <= _lsn(row["CheckpointLSN"]) < last,
                    "Data checkpoint outside backup LSN range")
        if kind == 5:
            require(full["IsCopyOnly"] is False and row["IsCopyOnly"] is False
                    and _guid(row["DifferentialBaseGUID"]) == _guid(full["BackupSetGUID"])
                    and _lsn(row["DatabaseBackupLSN"]) == _lsn(full["CheckpointLSN"])
                    and _lsn(row["DifferentialBaseLSN"]) == _lsn(full["FirstLSN"]),
                    "Incompatible differential base")
        if kind == 2:
            # The first log may overlap the data backup. Later regular logs must abut.
            require(row["IsCopyOnly"] is False and first <= end and
                    (not has_logs or (first == end and row["BeginsLogChain"] is False)),
                    "Missing, overlapping or restarted log chain")
            has_logs = True
            if stop:
                valid_until = _log_marker(row, stop, valid_until, index == len(headers) - 1)
        elif stop:
            require(finish < stop, "Data backup too late for STOPAT")
        end = last
    require(not stop or has_logs, "STOPAT requires logs")


def _check_stop_zone(conn, zone, stop_at, evidence):
    # SQL normalizes gaps and chooses one side of a fold. A bare STOPAT cannot
    # express that choice. Keep a conservative one-day margin on both sides.
    rows = _query(conn, """
        DECLARE @zone nvarchar(128) = ?, @point datetime2(0) = CONVERT(datetime2(0), ?, 126);
        SELECT DATEPART(TZOFFSET, DATEADD(day, -1, @point) AT TIME ZONE @zone) AS before_offset,
               DATEPART(TZOFFSET, DATEADD(day, 1, @point) AT TIME ZONE @zone) AS after_offset
        FROM sys.time_zone_info WHERE name = @zone
    """, (zone, stop_at))
    reason = "STOPAT requires a known time zone without a nearby clock change"
    if evidence is not None:
        require(rows, "STOPAT TimeZone not recognized on target")
    incomplete = "STOPAT clock evidence incomplete or ambiguous" if evidence is not None else reason
    require(len(rows) == 1, incomplete)
    before, after = rows[0].get("before_offset"), rows[0].get("after_offset")
    require(type(before) is int and type(after) is int, incomplete)
    if evidence is not None:
        evidence["clock"] = dict(zone=zone, before_minutes=before, after_minutes=after)
    require(before == after, reason)


def _server(conn):
    info, = _query(conn, """
        SELECT CONVERT(nvarchar(128), SERVERPROPERTY('ProductVersion')) AS product_version,
               CONVERT(nvarchar(128), SERVERPROPERTY('Edition')) AS edition,
               CONVERT(nvarchar(128), SERVERPROPERTY('ComputerNamePhysicalNetBIOS')) AS physical_host,
               IS_SRVROLEMEMBER('sysadmin') AS admin
    """)
    require(type(info["admin"]) is int and info["admin"] == 1, "Complete visibility requires a trusted lab sysadmin")
    return info


def preflight(conn, report, name, source_database, media, move, stop):
    report.update(phase="metadata", database=name, source_database=source_database)
    info = _server(conn)
    host = info["physical_host"]
    require(isinstance(host, str) and host and host.casefold() == platform.node().split(".")[0].casefold(),
            "MOVE requires SQL Server and Minion on the same host")
    major = int(info["product_version"].partition(".")[0])
    stop_at = stop.isoformat() if stop else None
    evidence = report.get("stop_at_report")
    if evidence is not None:
        evidence["target_major"] = major
    require(not stop or major >= 16, "STOPAT evidence requires a SQL Server 2022 or newer target")
    if any(item["url"] for item in media):
        _require_s3(info)
    _vacant(conn, name, move)
    headers = []
    for number, item in enumerate(media, 1):
        if evidence is not None:
            report["step"] = number
        header = _header(conn, item)
        headers.append(header)
        if evidence is not None:
            evidence["sets"].append(_time_evidence(number, header))
    _validate_chain(headers, source_database, stop, major, report)
    report.pop("step", None)
    if stop_at is not None:
        _check_stop_zone(conn, headers[0]["TimeZone"], stop_at, evidence)
    for number, (item, header) in enumerate(zip(media, headers), 1):
        if evidence is not None:
            report["step"] = number
        kind = {1: "full", 5: "differential", 2: "log"}[header["BackupType"]]
        files = _file_rows(conn, item)
        layout = _layout(files, move, number == 1)
        if number == 1:
            original = layout
        else:
            require(layout == original, "File layout changed during chain")
        report["plan"].append(dict(step=number, type=kind, position=item["position"],
                                   device="URL" if item["url"] else "DISK",
                                   backup_set_guid=_guid(header["BackupSetGUID"]),
                                   first_lsn=str(_lsn(header["FirstLSN"])),
                                   last_lsn=str(_lsn(header["LastLSN"])),
                                   no_recovery=True, move=move if number == 1 else {},
                                   stop_at=stop_at if kind == "log" else None))
    report["plan"].append(dict(step=len(media) + 1, type="recovery", no_recovery=False))
    report["phase"] = "verify"
    for step, item in zip(report["plan"][:-1], media, strict=True):
        report["step"] = step["step"]
        _query(conn, "RESTORE VERIFYONLY " + _from(item) + _options(item) + _move_sql(step["move"]))
        report["verified_media"].append(step["step"])
    report.pop("step", None)
    return headers


def _check_target(conn, name, move, expected_state, database_id=None):
    rows = _query(conn, """
        SELECT d.database_id, d.name, d.state_desc, f.name AS logical_name, f.physical_name
        FROM sys.databases AS d JOIN sys.master_files AS f ON d.database_id = f.database_id
        WHERE d.name = ?
    """, (name,))
    require(len(rows) == len(move), "Target or file set not verified")
    if database_id is None:
        database_id = rows[0]["database_id"]
    require(database_id > 4 and all(row["name"] == name and row["database_id"] == database_id
                                    and row["state_desc"] == expected_state for row in rows),
            "Unexpected target identity or state")
    observed = {row["logical_name"]: _path(row["physical_name"]).casefold() for row in rows}
    require(observed == {key: path.casefold() for key, path in move.items()}, "MOVE not verified")
    return database_id


def _check_history(conn, name, step, watermark):
    row, = _query(conn, """
        SELECT h.restore_history_id, b.backup_set_uuid, h.recovery, h.stop_at
        FROM msdb.dbo.restorehistory AS h
        JOIN msdb.dbo.backupset AS b ON h.backup_set_id = b.backup_set_id
        WHERE h.destination_database_name = ? AND h.restore_history_id > ?
          AND h.restore_type IN ('D', 'I', 'L')
    """, (name, watermark))
    require(row["restore_history_id"] > watermark and row["recovery"] is False
            and _guid(row["backup_set_uuid"]) == step["backup_set_guid"]
            and row["stop_at"] == stop_time(step["stop_at"]), "Restore history not verified")
    return row["restore_history_id"]


def _check_latest_restore(conn, name, watermark):
    # Another log restore can leave the database ID, state and MOVE paths unchanged.
    # Count media restores only, not VERIFYONLY or standalone recovery.
    latest, = _query(conn, """
        SELECT MAX(restore_history_id) AS watermark FROM msdb.dbo.restorehistory
        WHERE destination_database_name = ? AND restore_type IN ('D', 'I', 'L')
          AND backup_set_id IS NOT NULL
    """, (name,))
    require(latest["watermark"] == watermark, "Target restore history changed")


def _complete(report, number):
    report["completed_steps"].append(number)
    report["last_verified_step"] = number


def apply(conn, report, name, media, move, headers):
    """Consume only a fresh in-process plan. Never retry even a failed first step."""
    report["phase"] = "guard"
    baseline, = _query(conn, """
        SELECT COALESCE(MAX(restore_history_id), 0) AS watermark FROM msdb.dbo.restorehistory
    """)
    watermark = baseline["watermark"]
    target = quote_identifier(name)
    database_id = None
    for step, item, header in zip(report["plan"][:-1], media, headers, strict=True):
        report.update(phase="guard", step=step["step"])
        require(_header(conn, item) == header, "Media changed after verification")
        if database_id is None:
            _vacant(conn, name, move)
        else:
            _check_target(conn, name, move, "RESTORING", database_id)
            _check_latest_restore(conn, name, watermark)
        action = "LOG" if step["type"] == "log" else "DATABASE"
        sql = f"RESTORE {action} {target} " + _from(item) + _options(item) + ", NORECOVERY"
        sql += _move_sql(step["move"])
        if step["stop_at"]:
            sql += ", STOPAT = " + _literal(step["stop_at"])
        report["phase"] = "restore"
        _query(conn, sql)
        report["phase"] = "readback"
        database_id = _check_target(conn, name, move, "RESTORING", database_id)
        watermark = _check_history(conn, name, step, watermark)
        _complete(report, step["step"])

    report.update(phase="recovery", step=len(media) + 1)
    _check_target(conn, name, move, "RESTORING", database_id)
    _check_latest_restore(conn, name, watermark)
    _query(conn, f"RESTORE DATABASE {target} WITH RECOVERY")
    report["phase"] = "checks"
    _check_target(conn, name, move, "ONLINE", database_id)
    _check_latest_restore(conn, name, watermark)
    report["checks"] = dict(database_id=database_id, state="ONLINE", files_match=True)
    report["recovered"] = True
    _complete(report, report["step"])