"""No live engine: exercise the media API with a recording SQL boundary."""

import json
import os
from datetime import datetime
from uuid import UUID

import pytest

from saltext.mssql.modules import win_mssql_media_mod as media


@pytest.fixture
def server(tmp_path, monkeypatch):
    server = Server()
    monkeypatch.setattr(media, "__pillar__", {}, raising=False)
    monkeypatch.setattr(media, "_connect", lambda *args: server)
    monkeypatch.setattr(media._media, "_query", server.query)
    server.path = tmp_path / "new.bak"
    server.destination = str(server.path)
    if os.name != "nt":
        # Exercise Windows syntax and exclusive file creation on other CI platforms.
        server.destination = r"C:\Lab\new.bak"

        def vacant(path):
            if server.path.exists():
                raise media._media._storage.Refusal("Occupied")

        monkeypatch.setattr(media._media._storage, "check_destination", vacant)
        monkeypatch.setattr(media._media, "Path", lambda path: server.path, raising=False)
    return server


def test_preview(server):
    path = server.path
    result = server.call()
    assert result["result"] and result["phase"] == "preview"
    assert result["preview_id"] and not result["changed"]
    assert result["plan"]["retention_days"] == 7
    assert result["plan"]["destination"] == server.destination
    assert not path.exists()
    assert server.closed and len(server.sql) == 2
    assert all(sql.lstrip().startswith("SELECT") for sql in server.sql)


class Server:
    def __init__(self):
        self.sql = []
        self.closed = False
        self.fault = None
        self.headers = [
            dict(
                DatabaseName="Sales",
                BackupDescription="O'Brien",
                Position=1,
                IsCopyOnly=True,
                HasBackupChecksums=True,
                IsDamaged=False,
                IsSnapshot=False,
                HasIncompleteMetaData=False,
                BackupType=1,
                BindingID=str(UUID(int=23)),
                BackupSetGUID=str(UUID(int=99)),
                BackupStartDate=datetime(2026, 1, 1, 12, 30),
                BackupFinishDate=datetime(2026, 1, 1, 12, 35),
                ExpirationDate=datetime(2026, 1, 8, 12, 30),
            )
        ]
        self.db = dict(
            name="Sales",
            major=15,
            engine=2,
            admin=1,
            database_id=8,
            database_guid=str(UUID(int=23)),
            state_desc="ONLINE",
            replica_id=None,
            source_database_id=None,
        )
        self.probe = dict(file_exists=0, file_is_a_directory=0, parent_directory_exists=1, used=0)

    def call(self, **kwargs):
        options = dict(
            name="Sales", destination=self.destination, description="O'Brien", retention_days=7
        )
        options.update(kwargs)
        return media.backup_database(**options)

    def apply(self, **kwargs):
        options = dict(test=False, confirm=True, preview_id=self.call()["preview_id"])
        options.update(kwargs)
        return self.call(**options)

    @property
    def writes(self):
        return [sql for sql in self.sql if sql.startswith("BACKUP")]

    def close(self):
        self.closed = True

    def query(self, conn, sql, args=()):
        assert conn is self and self.timeout == 600
        self.sql.append(sql)
        if "sys.databases" in sql:
            return [self.db]
        if "sys.dm_os_file_exists" in sql:
            if self.fault == "occupied" and self.sql.count(sql) == 2:
                self.path.write_bytes(b"not ours")
            return [self.probe]
        if sql.startswith("BACKUP"):
            assert self.path.is_file() and self.path.stat().st_size == 0
            if self.fault == "deferred":
                raise RuntimeError("credential-sentinel " + sql)
            if self.fault == "ignored":
                return []
            if self.fault == "swap":
                self.path.rename(self.path.with_suffix(".old"))
            with self.path.open("ab") as target:
                target.write(b"fixture")
            return []
        if sql.startswith("RESTORE HEADERONLY"):
            return self.headers
        raise AssertionError(sql)


def test_native_options_exclusive_creation_and_repeat(server):
    result = server.apply()
    assert result["result"] and result["changed"] and result["verified"], result
    assert result["header"]["expiration_date"] == "2026-01-08T12:30:00"
    assert result["header"]["backup_set_guid"] == str(UUID(int=99))
    assert server.writes == [
        f"BACKUP DATABASE [Sales] TO DISK = N'{server.destination}' WITH COPY_ONLY, "
        "CHECKSUM, STOP_ON_ERROR, NOFORMAT, NOINIT, NOSKIP, DESCRIPTION = N'O''Brien', RETAINDAYS = 7"
    ]
    assert server.sql[-1] == f"RESTORE HEADERONLY FROM DISK = N'{server.destination}'"
    again = server.call(test=False, confirm=True, preview_id=result["preview_id"])
    assert not again["result"] and not again["changed"]
    assert len(server.writes) == 1 and server.path.read_bytes() == b"fixture"


@pytest.mark.parametrize(
    "options",
    [
        dict(confirm=False),
        dict(confirm=1),
        dict(confirm="True"),
        dict(confirm=None),
        dict(test="False"),
        dict(test=0),
        dict(test=None),
        dict(preview_id=None),
        dict(preview_id="wrong"),
        dict(description="Changed"),
        dict(retention_days=8),
    ],
)
def test_apply_requires_matching_preview_and_literal_consent(server, options):
    result = server.apply(**options)
    assert not result["result"] and not result["changed"]
    assert not server.writes and not server.path.exists()


@pytest.mark.parametrize(
    "options",
    [
        dict(description=""),
        dict(description="a\n"),
        dict(description="😀" * 128),
        dict(description=1),
        dict(retention_days=0),
        dict(retention_days=True),
        dict(retention_days=3651),
        dict(retention_days="7"),
        dict(retention_days=1.5),
        dict(instance_name=r"host\instance"),
        dict(name="tempdb"),
        dict(timeout=False),
        dict(destination="s3://bucket/new.bak"),
        dict(destination="C:/Aux.bak"),
        dict(destination="C:/a/trick:stream.bak"),
        dict(destination="C:/a/../new.bak"),
        dict(destination=r"\\server\share\backup.bak"),
        dict(destination="C:/Lab/test.mdf"),
    ],
)
def test_invalid_input_before_sql(server, options):
    result = server.call(**options)
    assert not result["result"] and result["phase"] == "input"
    assert not server.sql and not server.path.exists()


@pytest.mark.parametrize(
    "fields",
    [
        dict(name="sales"),
        dict(major=13),
        dict(engine=5),
        dict(admin=0),
        dict(database_id=3),
        dict(major=15.0),
        dict(engine=2.0),
        dict(admin="1"),
        dict(database_id=8.5),
        dict(state_desc="OFFLINE"),
        dict(replica_id="ag"),
        dict(source_database_id=8),
        dict(database_guid=str(UUID(int=50))),
    ],
)
def test_database_rechecked_before_apply(server, fields):
    token = server.call()["preview_id"]
    server.db.update(fields)
    result = server.call(test=False, confirm=True, preview_id=token)
    assert not result["result"] and result["phase"] == "preflight"
    assert not server.writes and not server.path.exists()


@pytest.mark.parametrize(
    "fields",
    [
        dict(file_exists=1),
        dict(file_is_a_directory=1),
        dict(used=1),
        dict(parent_directory_exists=0),
        dict(file_exists=None),
    ],
)
def test_sql_must_confirm_vacancy(server, fields):
    server.probe.update(fields)
    result = server.call()
    assert not result["result"] and "unavailable" in result["error"]
    assert not server.writes and not server.path.exists()


def test_file_created_after_last_sql_probe_is_preserved(server):
    server.fault = "occupied"
    result = server.apply()
    assert not result["result"] and not result["changed"] and result["phase"] == "reserve"
    assert not server.writes and server.path.read_bytes() == b"not ours"


@pytest.mark.parametrize(
    "fields",
    [
        dict(DatabaseName="wrong"),
        dict(BackupDescription="credential-sentinel"),
        dict(BackupSetGUID=None),
        dict(BindingID=str(UUID(int=77))),
        dict(BackupType=2),
        dict(IsCopyOnly=False),
        dict(HasBackupChecksums=False),
        dict(IsDamaged=True),
        dict(HasIncompleteMetaData=True),
        dict(IsSnapshot=True),
        dict(Position=2),
        dict(Position=True),
        dict(BackupType=True),
        dict(ExpirationDate=None),
        dict(ExpirationDate=datetime(2026, 1, 7)),
        dict(ExpirationDate=datetime(2026, 1, 9)),
    ],
)
def test_wrong_header_is_not_success(server, fields):
    server.headers[0].update(fields)
    result = server.apply()
    assert not result["result"] and not result["verified"] and result["changed"]
    assert result["phase"] == "header" and len(server.writes) == 1
    assert "credential-sentinel" not in json.dumps(result)


@pytest.mark.parametrize("count", [0, 2])
def test_exactly_one_set(server, count):
    server.headers *= count
    result = server.apply()
    assert not result["result"] and result["phase"] == "header" and len(server.writes) == 1


@pytest.mark.parametrize("fault", ["deferred", "ignored", "swap"])
def test_uncertain_write_never_replayed_or_removed(server, fault, caplog):
    server.fault = fault
    result = server.apply()
    assert not result["result"] and result["changed"] and not result["verified"]
    assert len(server.writes) == 1 and server.path.exists() and server.closed
    assert "credential-sentinel" not in json.dumps(result) + caplog.text


def test_windows_loader_name_and_example(monkeypatch):
    monkeypatch.setattr(media, "_is_windows", lambda: False)
    assert media.__virtual__()[0] is False
    monkeypatch.setattr(media, "_is_windows", lambda: True)
    assert media.__virtual__() == "win_mssql_media"
    assert "win_mssql_media.backup_database" in media.backup_database.__doc__
    assert "test=True" in media.backup_database.__doc__


def test_quoted_identifier_and_unicode_description(server):
    server.db["name"] = server.headers[0]["DatabaseName"] = "Sales]Archive"
    description = "Срез 'до'" + "x" * 246
    server.headers[0]["BackupDescription"] = description
    options = dict(name="Sales]Archive", description=description)
    token = server.call(**options)["preview_id"]
    result = server.call(**options, test=False, confirm=True, preview_id=token)
    assert result["result"] and "[Sales]]Archive]" in server.writes[0]
    assert "DESCRIPTION = N'Срез ''до''" in server.writes[0]


def test_connection_failure_never_echoes_credentials(server, monkeypatch, caplog):
    def fail(*args):
        raise RuntimeError("credential-sentinel")

    monkeypatch.setattr(media, "_connect", fail)
    result = server.call()
    assert not result["result"] and result["phase"] == "connect"
    assert "credential-sentinel" not in json.dumps(result) + caplog.text
    assert not server.sql and not server.path.exists()
