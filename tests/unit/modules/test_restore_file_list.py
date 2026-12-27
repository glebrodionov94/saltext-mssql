"""Standalone backup file inventory against a recording ODBC fixture."""

import json
from decimal import Decimal
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_restore_mod as restore
from tests.unit.modules.test_restore_chain import Server


@pytest.fixture
def server(monkeypatch):
    db = Server()
    for row in db.files:
        row.update(Size=Decimal("8388608"), SnapshotURL="SENTINEL")
    monkeypatch.setattr(restore, "__pillar__", {}, raising=False)
    monkeypatch.setattr(restore, "_connect", Mock(return_value=db))
    return db


def test_file_list_reads_selected_disk_set_only(server):
    result = restore.file_list("C:/Lab/set's.bak", position=2, instance_name="LAB", timeout=60)
    restore._connect.assert_called_once_with("LAB", {}, 30, "master")
    assert server.closed and server.sql == [
        r"RESTORE FILELISTONLY FROM DISK = N'C:\Lab\set''s.bak' WITH FILE = 2, CHECKSUM, STOP_ON_ERROR"
    ]
    assert result["result"] is True and result["position"] == 2 and result["device"] == "DISK"
    assert result["files"] == [
        dict(logical_name="Sales", physical_name="C:/Old/Sales", type="D", file_id=1,
             size_bytes=8388608, is_present=True),
        dict(logical_name="Sales_log", physical_name="C:/Old/Sales_log", type="L", file_id=2,
             size_bytes=8388608, is_present=True),
    ]
    assert "SENTINEL" not in json.dumps(result)


@pytest.mark.parametrize("options", [
    {"source": "../other.bak"}, {"source": "C:/Lab/../a.bak"}, {"source": "C:/Lab/CON"},
    {"source": "//server/share/test.bak"}, {"source": None}, {"instance_name": "host;UID=x"},
    {"position": True}, {"position": 0}, {"position": 32768}, {"position": "2;DROP"},
    {"timeout": True}, {"timeout": 0}, {"timeout": 86401}, {"timeout": 1.5},
    {"source": "s3://user:SENTINEL@store/lab/a"}, {"source": "s3://store/lab/a?SENTINEL"},
    {"source": "s3://store/lab/a", "position": 2},
])
def test_file_list_rejects_input_before_connect(server, options):
    result = restore.file_list(**{"source": "C:/Lab/sets.bak", **options})
    assert result["result"] is False and result["files"] == []
    assert "SENTINEL" not in str(result)
    restore._connect.assert_not_called()


@pytest.mark.parametrize("change", [
    None, {"LogicalName": None}, {"PhysicalName": ""}, {"FileId": True}, {"Type": "?"},
    {"Size": Decimal("0.5")}, {"Size": -1}, {"IsPresent": None},
    {"PhysicalName": "https://store/lab/data.mdf?sig=SENTINEL"},
])
def test_file_list_refuses_incomplete_metadata(server, change):
    if change is None:
        server.files.clear()
    else:
        server.files[-1].update(change)
    result = restore.file_list("C:/Lab/sets.bak", timeout=60)
    assert server.closed and len(server.sql) == 1 and "FILE = 1," in server.sql[0]
    assert result["result"] is False and result["files"] == []
    assert "SENTINEL" not in str(result)


def test_file_list_discards_rows_on_deferred_error(server, caplog):
    server.fail_after = "RESTORE FILELISTONLY"
    result = restore.file_list("C:/Lab/sets.bak", timeout=60)
    assert server.closed and len(server.sql) == 1 and not server.writes
    assert result["result"] is False and result["files"] == []
    assert "SENTINEL" not in str(result) + caplog.text
    assert "sets.bak" not in str(result) + caplog.text


@pytest.mark.parametrize("case", ["supported", "unsupported", "ambiguous"])
def test_file_list_native_url_checks_capability_and_single_set(server, case):
    server.headers = [dict(server.headers[0], Position=1)]
    if case == "unsupported":
        server.edition = "Express Edition"
    if case == "ambiguous":
        server.headers.append(dict(server.headers[0], Position=2))
    result = restore.file_list("s3://store.example:9000/lab/one.bak", timeout=60)
    assert server.closed and not server.writes and "one.bak" not in str(result)
    assert "SERVERPROPERTY" in server.sql[0]
    expected = []
    if case != "unsupported":
        expected.append("RESTORE HEADERONLY FROM URL = N's3://store.example:9000/lab/one.bak'")
    if case == "supported":
        assert result["result"] is True and result["device"] == "URL" and result["position"] == 1
        expected.append("RESTORE FILELISTONLY FROM URL = N's3://store.example:9000/lab/one.bak'"
                        " WITH CHECKSUM, STOP_ON_ERROR")
    else:
        assert result["result"] is False and result["files"] == []
    assert server.sql[1:] == expected
