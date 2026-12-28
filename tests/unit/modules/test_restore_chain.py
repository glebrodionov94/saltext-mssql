"""Recording native ODBC fixtures only: never connect to SQL Server."""

import json
import platform
from datetime import datetime
from decimal import Decimal
from uuid import UUID

import pytest

from saltext.mssql.modules import win_mssql_restore_mod as restore
from saltext.mssql.utils import _storage

MOVE = {"Sales": "D:/Lab/New.mdf", "Sales_log": "D:/Lab/New.ldf"}
MEDIA = [{"source": "C:/Lab/sets.bak", "position": n} for n in (2, 3, 4, 5)]
STOP = "2026-03-01T10:35:00"
BASE = Decimal("90000000000000000001")


def guid(number):
    return str(UUID(int=number))


def at(minute):
    return datetime(2026, 3, 1, 10, minute)


def header(pos, kind, start, end, minute):
    return dict(
        Position=pos, BackupType=kind, DatabaseName="Sales", FamilyGUID=guid(20),
        BindingID=guid(21), FirstRecoveryForkID=guid(22), RecoveryForkID=guid(22),
        ForkPointLSN=None, BackupSetGUID=guid(pos), IsCopyOnly=False, IsDamaged=False,
        IsSnapshot=False, HasIncompleteMetaData=False, HasBackupChecksums=True,
        HasBulkLoggedData=False, BeginsLogChain=False, FirstLSN=BASE + start,
        LastLSN=BASE + end, CheckpointLSN=BASE + start, BackupFinishDate=at(minute),
        BackupStartDate=at(minute - 1), TimeZone="UTC", RecoveryModel="FULL", SoftwareVersionMajor=16,
        LastValidRestoreTime=at(minute - 1) if kind == 2 else None,
    )


class Server:
    timeout = None

    def __init__(self):
        self.headers = [
            header(2, 1, 0, 10, 10),
            dict(header(3, 5, 15, 20, 20), DatabaseBackupLSN=BASE,
                 DifferentialBaseLSN=BASE, DifferentialBaseGUID=guid(2)),
            header(4, 2, 5, 30, 30),
            header(5, 2, 30, 40, 40),
        ]
        self.files = [
            dict(LogicalName=name, Type=kind, FileId=i, UniqueId=guid(40 + i),
                 PhysicalName="C:/Old/" + name, IsPresent=True, DropLSN=None)
            for i, (name, kind) in enumerate(zip(MOVE, "DL"), 1)
        ]
        self.sql = []
        self.target = None
        self.probe = dict(file_exists=0, file_is_a_directory=0, parent_directory_exists=1, used=0)
        self.edition = "Developer Edition"
        self.closed = False
        self.fail_after = None
        self.admin = 1
        self.offsets = (0, 0)
        self.bad_history = None
        self.final_state = "ONLINE"
        self.bad_files = False
        self.drift = None

    def cursor(self):
        assert self.timeout == 60
        return Cursor(self)

    def close(self):
        self.closed = True

    def query(self, sql, args):
        self.sql.append(sql)
        if sql.startswith("RESTORE HEADERONLY"):
            if self.drift == "media" and self.writes:
                self.headers[1]["BackupSetGUID"] = guid(96)
            return self.headers
        if sql.startswith("RESTORE FILELISTONLY"):
            return self.files
        if "AT TIME ZONE" in sql:
            self.zone_args = args
            if self.offsets is None:
                return []
            return [dict(before_offset=self.offsets[0], after_offset=self.offsets[1])]
        if "SERVERPROPERTY" in sql:
            return [dict(product_version="16.0.1000.6", edition=self.edition, admin=self.admin,
                         physical_host=platform.node().split(".")[0])]
        if "sys.dm_os_file_exists" in sql:
            return [self.probe]
        if "DB_ID" in sql:
            if self.drift == "target" and any("VERIFYONLY" in s for s in self.sql):
                self.target = 9
            return [dict(target_id=self.target)]
        if sql.startswith("RESTORE VERIFYONLY"):
            return []
        if "MAX(restore_history_id)" in sql:
            if "destination_database_name" in sql:
                assert args == ("Lab",)
                return [dict(watermark=100 + sum("NORECOVERY" in sql for sql in self.writes))]
            return [dict(watermark=100)]
        n = len(self.writes)
        if "msdb.dbo.restorehistory" in sql:
            return [dict(restore_history_id=100 + n, recovery=False,
                         backup_set_uuid=guid(90 if n == self.bad_history else 1 + n),
                         stop_at=at(35) if "STOPAT =" in self.writes[-1] else None)]
        if "sys.databases" in sql:
            state = self.final_state if self.writes[-1].endswith("WITH RECOVERY") else "RESTORING"
            return [dict(database_id=8, state_desc=state, name="Lab", logical_name=key,
                         physical_name="X:/bad" if self.bad_files else path.replace("/", "\\"))
                    for key, path in MOVE.items()]
        if sql.startswith(("RESTORE DATABASE", "RESTORE LOG")):
            return []
        raise AssertionError(sql)

    @property
    def writes(self):
        return [s for s in self.sql if s.startswith(("RESTORE DATABASE", "RESTORE LOG"))]


class Cursor:
    def __init__(self, server):
        self.server = server

    def execute(self, sql, args=()):
        rows = self.server.query(sql, args)
        self.description = [(col,) for col in dict.fromkeys(k for row in rows for k in row)] or None
        self.rows = [tuple(row.get(col[0]) for col in self.description) for row in rows]

    def __iter__(self):
        return iter(self.rows)

    def nextset(self):
        if self.server.fail_after and self.server.fail_after in self.server.sql[-1]:
            raise RuntimeError("SENTINEL " + self.server.sql[-1])
        return False

    def close(self):
        pass


def call(monkeypatch, server, **kwargs):
    monkeypatch.setattr(_storage, "check_destination", getattr(server, "check", lambda _: None))
    monkeypatch.setattr(restore, "__pillar__", {}, raising=False)
    monkeypatch.setattr(restore, "_connect", lambda *a: server)
    options = dict(name="Lab", source_database="Sales", media=MEDIA, move=MOVE,
                   stop_at=STOP, timeout=60)
    return restore.restore_chain(**{**options, **kwargs})


@pytest.mark.parametrize("fields", [{"used": False}, {"file_exists": 0.0},
                                    {"file_is_a_directory": 0.0}, {"parent_directory_exists": 1.0}])
def test_invalid_move_flags(monkeypatch, fields):
    server = Server()
    server.probe.update(fields)
    assert not call(monkeypatch, server, test=False, confirm=True)["result"]
    assert not server.writes


def test_move_rejects_nonlocal_engine(monkeypatch):
    server = Server()
    query = server.query

    def remote(sql, args):
        rows = query(sql, args)
        if "SERVERPROPERTY" in sql:
            rows[0]["physical_host"] = "foreign-" + platform.node()
        return rows

    server.query = remote
    result = call(monkeypatch, server, test=False, confirm=True)
    assert not result["result"] and "same host" in result["error"] and not server.writes


def test_move_checked_again_before_first_write(monkeypatch):
    server = Server()

    def check(path):
        if any("VERIFYONLY" in sql for sql in server.sql):
            raise _storage.Refusal("junction")

    server.check = check
    result = call(monkeypatch, server, test=False, confirm=True)
    assert not result["result"] and result["phase"] == "guard" and not server.writes


def test_bound_preview(monkeypatch):
    first = call(monkeypatch, Server(), instance_name="LAB#1")["preview_id"]
    other = Server()
    other.headers[-1]["BackupSetGUID"] = guid(98)
    opts = dict(test=False, confirm=True, preview_id=first, instance_name="LAB#1")
    assert not call(monkeypatch, other, **opts)["result"] and not other.writes
    assert call(monkeypatch, Server(), **opts)["result"]
    assert call(monkeypatch, Server(), instance_name="LAB-1")["phase"] == "input"


def test_preview_inspects_selected_media_without_recovery(monkeypatch):
    server = Server()
    result = call(monkeypatch, server)
    assert result["result"] is True, result
    assert server.closed and not server.writes
    assert [s["type"] for s in result["plan"]] == ["full", "differential", "log", "log", "recovery"]
    assert result["verified_media"] == [1, 2, 3, 4]
    assert result["completed_steps"] == [] and result["recovered"] is None
    assert result["plan"][0]["move"]["Sales"].endswith("New.mdf")
    for i, step in enumerate(result["plan"][:-1], 2):
        assert step["position"] == i and step["no_recovery"] is True
        assert step["stop_at"] == (STOP if i >= 4 else None)
        for verb in ("FILELISTONLY", "VERIFYONLY"):
            assert any(s.startswith("RESTORE " + verb) and f"FILE = {i}" in s for s in server.sql)
    json.dumps(result)


@pytest.mark.parametrize("index,field,value", [
    (0, "DatabaseName", "Other"), (1, "FamilyGUID", guid(99)), (2, "BindingID", guid(99)),
    (1, "DatabaseBackupLSN", BASE + 1), (1, "DifferentialBaseLSN", BASE + 1),
    (1, "DifferentialBaseGUID", guid(99)), (0, "IsCopyOnly", True), (1, "BackupType", 1),
    (2, "FirstRecoveryForkID", guid(99)), (3, "RecoveryForkID", guid(99)),
    (3, "FirstLSN", BASE + 31), (3, "FirstLSN", float(BASE)), (3, "LastLSN", BASE + 30),
    (3, "LastValidRestoreTime", None), (3, "LastValidRestoreTime", at(35)),
    (2, "LastValidRestoreTime", at(36)), (2, "HasBulkLoggedData", True),
    (0, "HasBackupChecksums", False), (1, "IsDamaged", True), (2, "IsSnapshot", True),
    (2, "RecoveryModel", "SIMPLE"), (0, "RecoveryModel", "SIMPLE"),
    (0, "TimeZone", None), (3, "TimeZone", "Other"), (0, "SoftwareVersionMajor", 0),
    (3, "HasIncompleteMetaData", True), (3, "BackupSetGUID", guid(4)),
    (0, "FamilyGUID", None), (3, "BeginsLogChain", True), (0, "SoftwareVersionMajor", 17),
])
def test_invalid_chain(monkeypatch, index, field, value):
    server = Server()
    server.headers[index][field] = value
    result = call(monkeypatch, server)
    assert result["result"] is False and not result["verified_media"] and not server.writes


@pytest.mark.parametrize("options", [
    {"media": MEDIA[:2] + MEDIA[3:]}, {"media": MEDIA[1:]}, {"media": MEDIA[:2]},
    {"stop_at": "2026-03-01T10:19:00"}, {"stop_at": "2026-03-01T10:45:00"},
    {"stop_at": STOP + "Z"}, {"stop_at": STOP + "'"}, {"stop_at": 0},
])
def test_missing_log_or_invalid_stop(monkeypatch, options):
    server = Server()
    assert call(monkeypatch, server, **options)["result"] is False
    assert not server.writes


def test_copy_only_full_without_diff_or_stop(monkeypatch):
    server = Server()
    server.headers[0]["IsCopyOnly"] = True
    result = call(monkeypatch, server, media=MEDIA[:1], stop_at=None)
    assert result["result"] and result["verified_media"] == [1]
    assert result["plan"][0]["last_lsn"] == str(BASE + 10)


@pytest.mark.parametrize("options", [
    {"name": "SALES"}, {"name": "master"}, {"name": "bad\0"}, {"name": ""},
    {"instance_name": None}, {"timeout": False}, {"timeout": 0}, {"confirm": "True"},
    {"media": []}, {"media": [{"source": "C:/Lab/sets.bak"}]},
    {"media": [{"source": "C:/Lab/sets.bak", "position": 2, "replace": True}]},
    {"media": [{"source": "C:/Lab/sets.bak", "position": True}]},
    {"media": [{"source": "C:/Lab/sets.bak", "position": "2;DROP"}]},
    {"media": [{"source": "s3://user:secret@store/abc/a", "position": 1}]},
    {"media": [{"source": "s3://store/abc/a?secret", "position": 1}]},
    {"media": [{"source": "s3://store/abc/a", "position": 2}]},
    {"media": [{"source": "https://store/abc/a", "position": 1}]},
])
def test_refuse_before_sql(monkeypatch, options):
    server = Server()
    result = call(monkeypatch, server, **options)
    assert result["result"] is False and not server.sql and not server.closed
    assert "secret" not in str(result)


@pytest.mark.parametrize("path", [
    "relative", "C:lab.bak", "//host/share/file", "/path", "C:/Lab/../a", "C:/Lab/a:stream",
    "C:/Lab/NUL.mdf", "C:/Lab/a. ", "C:/Lab/a?", "D:/lab/NEW.LDF", "c:/lab/sets.bak",
    "C:/Old/Sales", "C:/Lab/", "C:/Lab/./a", "C:/Lab/x\n", "C:/Lab/COM1.log",
])
def test_invalid_move(monkeypatch, path):
    server = Server()
    result = call(monkeypatch, server, move={**MOVE, "Sales": path})
    assert result["result"] is False and not result["verified_media"] and not server.writes


@pytest.mark.parametrize("key,value", [
    ("file_exists", 1), ("file_is_a_directory", 1), ("parent_directory_exists", 0),
    ("used", 1), ("file_exists", None),
])
def test_file_conflict(monkeypatch, key, value):
    server = Server()
    server.probe[key] = value
    assert call(monkeypatch, server)["result"] is False
    assert not server.writes


def test_existing_target(monkeypatch):
    server = Server()
    server.target = 9
    assert call(monkeypatch, server)["result"] is False
    assert not server.writes


@pytest.mark.parametrize("change", ["ambiguous", "missing", "renamed", "container", "duplicate"])
def test_ambiguous_metadata(monkeypatch, change):
    server = Server()
    if change == "ambiguous":
        server.headers.append(server.headers[0])
    elif change == "missing":
        server.headers.pop()
    elif change == "renamed":
        server.files[0]["LogicalName"] = "Other"
    elif change == "container":
        server.files[0]["Type"] = "S"
    else:
        server.files.append(server.files[0])
    assert not call(monkeypatch, server)["result"]
    assert not server.writes


@pytest.mark.parametrize("edition,allowed", [("Express Edition", False), ("Developer Edition", True)])
def test_native_url_only(monkeypatch, edition, allowed):
    server = Server()
    server.edition = edition
    server.headers = [dict(server.headers[0], Position=1)]
    media = [{"source": "s3://store.example:9000/lab/one.bak", "position": 1}]
    result = call(monkeypatch, server, media=media, stop_at=None)
    assert result["result"] is allowed and not server.writes
    reads = [s for s in server.sql if s.startswith("RESTORE")]
    assert bool(reads) is allowed
    assert all("FROM URL = N's3://" in s and "FILE =" not in s for s in reads)


@pytest.mark.parametrize("options", [
    {"test": False}, {"test": False, "confirm": 1}, {"test": False, "confirm": "True"},
    {"test": 0, "confirm": True}, {"test": "False", "confirm": True},
    {"test": None, "confirm": True}, {"test": False, "confirm": None},
])
def test_consent(monkeypatch, options):
    server = Server()
    result = call(monkeypatch, server, **options)
    assert not result["result"] and not server.sql and not server.closed


def test_confirm_alone_is_preview(monkeypatch):
    server = Server()
    result = call(monkeypatch, server, confirm=True)
    assert result["result"] and not server.writes and result["phase"] == "preview"


@pytest.mark.parametrize("drop_lsn", [
    BASE, 1, -1, Decimal("0.1"), Decimal("NaN"), Decimal("sNaN"), Decimal("Infinity"),
    False, True, 0.0, "0", "",
])
def test_dropped_or_invalid_file_refused_before_restore(monkeypatch, drop_lsn):
    server = Server()
    server.files[1]["DropLSN"] = drop_lsn
    result = call(monkeypatch, server, test=False, confirm=True)
    assert result["result"] is False and result["phase"] == "metadata"
    assert result["error"] == "Dropped file or invalid DropLSN"
    assert not result["verified_media"] and not server.writes


@pytest.mark.parametrize("drop_lsn", [None, Decimal(0), 0])
def test_ordered_recovery(monkeypatch, drop_lsn):
    server = Server()
    for row in server.files:
        row["DropLSN"] = drop_lsn
    result = call(monkeypatch, server, test=False, confirm=True)
    assert result["result"] and result["recovered"] is True, (result, server.sql[-1:])
    assert result["completed_steps"] == [1, 2, 3, 4, 5]
    assert result["last_verified_step"] == 5
    assert result["checks"] == {"database_id": 8, "state": "ONLINE", "files_match": True}
    assert server.closed and len(server.writes) == 5
    assert server.writes[-1] == "RESTORE DATABASE [Lab] WITH RECOVERY"
    before = server.sql[:server.sql.index(server.writes[0])]
    assert sum("VERIFYONLY" in s for s in before) == 4
    for pos, sql in enumerate(server.writes[:-1], 2):
        assert sql.startswith("RESTORE LOG [Lab]" if pos >= 4 else "RESTORE DATABASE [Lab]")
        assert "REPLACE" not in sql and "CHECKSUM" in sql and "NORECOVERY" in sql
        assert f"FILE = {pos}" in sql
        assert (f"STOPAT = N'{STOP}'" in sql) == (pos >= 4)
        assert sql.count("MOVE ") == (2 if pos == 2 else 0)


@pytest.mark.parametrize("attr,value,attempts,completed", [
    ("fail_after", "RESTORE VERIFYONLY", 0, []),
    ("fail_after", "RESTORE LOG", 3, [1, 2]),
    ("fail_after", "WITH RECOVERY", 5, [1, 2, 3, 4]),
    ("bad_history", 2, 2, [1]), ("final_state", "RESTORING", 5, [1, 2, 3, 4]),
    ("bad_files", True, 1, []), ("drift", "target", 0, []), ("drift", "media", 1, [1]),
])
def test_stop_at_last_verified_step(monkeypatch, attr, value, attempts, completed, caplog):
    server = Server()
    setattr(server, attr, value)
    result = call(monkeypatch, server, test=False, confirm=True)
    assert not result["result"] and result["recovered"] is not True
    assert server.closed and len(server.writes) == attempts
    assert result["completed_steps"] == completed
    assert result["last_verified_step"] == (completed[-1] if completed else None)
    assert "SENTINEL" not in str(result) + caplog.text
    assert result["verified_media"] == ([] if value == "RESTORE VERIFYONLY" else [1, 2, 3, 4])


def test_bad_chain_cannot_apply(monkeypatch):
    server = Server()
    result = call(monkeypatch, server, media=MEDIA[:2] + MEDIA[3:], test=False, confirm=True)
    assert result["phase"] == "metadata" and not result["result"] and not server.writes


@pytest.mark.parametrize("field,value", [("FileId", 2), ("FileId", None), ("UniqueId", guid(42))])
def test_ambiguous_file_identity(monkeypatch, field, value):
    server = Server()
    server.files[0][field] = value
    result = call(monkeypatch, server, test=False, confirm=True)
    assert not result["result"] and not server.writes


def test_no_visibility(monkeypatch):
    server = Server()
    server.admin = None
    result = call(monkeypatch, server, test=False, confirm=True)
    assert not result["result"] and not server.writes and not result["verified_media"]


def test_partial_verification(monkeypatch):
    server = Server()
    server.fail_after = "VERIFYONLY FROM DISK = N'C:\\Lab\\sets.bak' WITH FILE = 4"
    result = call(monkeypatch, server, test=False, confirm=True)
    assert not result["result"] and result["verified_media"] == [1, 2] and not server.writes
    assert result["phase"] == "verify" and result["step"] == 3


def test_quoting_and_no_replay(monkeypatch):
    server = Server()
    server.fail_after = "RESTORE DATABASE"
    result = call(monkeypatch, server, name="Lab]1", test=False, confirm=True,
                  move={**MOVE, "Sales": "D:/Lab/o'ne.mdf"},
                  media=[{"source": "D:/Lab/set's.bak", "position": 2}], stop_at=None)
    assert not result["result"] and not result["completed_steps"]
    sql, = server.writes
    assert "[Lab]]1]" in sql and "set''s.bak" in sql and "o''ne.mdf" in sql


def test_disk_without_stop_on_older_media(monkeypatch):
    server = Server()
    for row in server.headers:
        row.update(SoftwareVersionMajor=15, TimeZone=None, LastValidRestoreTime=None)
    result = call(monkeypatch, server, stop_at=None)
    assert result["result"] and not server.writes
    assert result["database"] == "Lab" and result["source_database"] == "Sales"
    assert result["plan"][0]["device"] == "DISK"


def test_data_checkpoint_can_follow_first_lsn_without_stop(monkeypatch):
    server = Server()
    for row in server.headers:
        row.update(SoftwareVersionMajor=15, TimeZone=None, LastValidRestoreTime=None)
    server.headers[0]["CheckpointLSN"] = BASE + 1
    server.headers[1]["DatabaseBackupLSN"] = BASE + 1
    server.headers[1]["CheckpointLSN"] = BASE + 19
    result = call(monkeypatch, server, stop_at=None, test=False, confirm=True)
    assert result["result"] and result["last_verified_step"] == 5
    assert not any("AT TIME ZONE" in sql or "STOPAT" in sql for sql in server.sql)


def test_windows_only(monkeypatch):
    monkeypatch.setattr(restore, "_is_windows", lambda: False)
    assert restore.__virtual__()[0] is False
    monkeypatch.setattr(restore, "_is_windows", lambda: True)
    assert restore.__virtual__() == "win_mssql_restore"


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("checkpoint", [None, BASE - 1, BASE + 20, float(BASE)])
def test_data_checkpoint_must_be_inside_backup(monkeypatch, index, checkpoint):
    server = Server()
    server.headers[index]["CheckpointLSN"] = checkpoint
    # Even a matching differential reference cannot legitimize an impossible checkpoint.
    if index == 0:
        server.headers[1]["DatabaseBackupLSN"] = checkpoint
    result = call(monkeypatch, server, test=False, confirm=True)
    assert not result["result"] and result["phase"] == "metadata"
    assert not server.writes and not result["verified_media"]


@pytest.mark.parametrize("after", [1, 4, 5])
def test_unplanned_restore_stops_chain_even_if_paths_and_state_match(monkeypatch, after):
    server = Server()
    query = server.query
    reads = 0

    def competing_restore(sql, args):
        nonlocal reads
        rows = query(sql, args)
        if "sys.databases" in sql and len(server.writes) == after:
            reads += 1
        # First RESTORING read verifies our write; the next guards a new operation.
        if "msdb.dbo.restorehistory" in sql and reads >= (1 if after == 5 else 2):
            return [dict(watermark=999, restore_history_id=999, backup_set_uuid=guid(90),
                         recovery=False, stop_at=None)]
        return rows

    monkeypatch.setattr(server, "query", competing_restore)
    result = call(monkeypatch, server, test=False, confirm=True)
    assert result["result"] is False and result["recovered"] is None
    assert len(server.writes) == after
    assert result["completed_steps"] == list(range(1, min(after, 4) + 1))
    assert result["last_verified_step"] == min(after, 4)
    assert result["error"] == "Target restore history changed"


@pytest.mark.parametrize("stop,offsets", [
    ("2026-03-08T02:35:00", (-480, -420)),  # skipped local hour
    ("2026-11-01T01:35:00", (-420, -480)),  # repeated local hour
    ("2026-03-01T10:35:00", None),  # zone unknown on target
    ("2026-03-01T10:35:00", (0, False)),  # incomplete offset evidence
])
def test_stop_requires_unambiguous_source_clock(monkeypatch, stop, offsets):
    server = Server()
    point = datetime.fromisoformat(stop)
    for row in server.headers:
        row["TimeZone"] = "Pacific Standard Time"
        for key in ("BackupStartDate", "BackupFinishDate", "LastValidRestoreTime"):
            if row[key]:
                row[key] = point.replace(minute=row[key].minute)
    server.offsets = offsets
    result = call(monkeypatch, server, stop_at=stop, test=False, confirm=True)
    assert server.zone_args == ("Pacific Standard Time", stop)
    assert result["error"] == "STOPAT requires a known time zone without a nearby clock change"
    assert result["phase"] == "metadata" and not result["result"]
    assert not result["verified_media"] and not server.writes