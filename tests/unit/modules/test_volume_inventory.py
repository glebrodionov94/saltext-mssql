"""Offline volume inventory contracts."""

import json
from unittest.mock import MagicMock

import pytest

from saltext.mssql.modules import win_mssql_storage_mod as api


@pytest.fixture
def reader(monkeypatch):
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    monkeypatch.setattr(api, "connect", MagicMock())
    cursor = api.connect.return_value.cursor.return_value
    cursor.fetchone.return_value = (1,)
    return cursor


def test_mounts_are_not_per_file_capacity(reader):
    reader.__iter__.return_value = [
        ("D:\\", "ReFS", 2**45, 80, 3),
        ("C:\\", "NTFS", 2**44, 0, 2**20),
        ("d:\\", "ReFS", 2**45, 70, 5),
    ]
    result = api.volumes("LAB")
    assert json.loads(json.dumps(result)) == {
        "result": True,
        "unavailable_file_count": 0,
        "volumes": [
            {"mount_point": "C:\\", "file_system_type": "NTFS", "total_bytes": 2**44,
             "available_bytes": 0, "file_count": 1, "sql_allocated_bytes": 2**33},
            {"mount_point": "D:\\", "file_system_type": "ReFS", "total_bytes": 2**45,
             "available_bytes": 70, "file_count": 2, "sql_allocated_bytes": 65536},
        ],
    }
    api.connect.assert_called_once_with("LAB", {}, 15, "master")
    reader.close.assert_called_once_with()
    api.connect.return_value.close.assert_called_once_with()
    assert reader.execute.call_count == 2
    sql = reader.execute.call_args.args[0].lower()
    assert "outer apply sys.dm_os_volume_stats" in sql
    assert "sys.master_files" in sql and "database_id <> 2" in sql
    assert "tempdb.sys.database_files" in sql
    assert "physical_name" not in sql


def test_missing_samples_and_offline_files(reader):
    reader.__iter__.return_value = [
        (None, None, None, None, 100),
        ("", None, None, None, 10),
        ("E:\\", None, None, None, 1),
        ("E:\\", "NTFS", 50000, 25, 1),
        ("F:\\", None, None, None, 1),
    ]
    result = api.volumes()
    assert result["result"] is True
    assert result["unavailable_file_count"] == 2
    first, second = result["volumes"]
    assert first["file_count"] == 2
    assert first["file_system_type"] == "NTFS"
    assert first["total_bytes"] == 50000 and first["available_bytes"] == 25
    assert second["total_bytes"] is second["available_bytes"] is None
    sql = reader.execute.call_args.args[0].lower()
    assert "d.state = 0 and f.state = 0" in sql and "where usable = 0" in sql


@pytest.mark.parametrize("permission", [0, None])
def test_denied(reader, permission):
    reader.fetchone.return_value = (permission,)
    assert api.volumes()["result"] is False
    reader.execute.assert_called_once()
    sql = reader.execute.call_args.args[0]
    for name in ("VIEW ANY DEFINITION", "VIEW ANY DATABASE", "VIEW SERVER STATE",
                 "VIEW SERVER PERFORMANCE STATE"):
        assert name in sql
    reader.close.assert_called_once_with()
    api.connect.return_value.close.assert_called_once_with()


def test_query_error_redacted(reader):
    reader.__iter__.side_effect = RuntimeError("private path")
    result = api.volumes()
    assert result["result"] is False and "private" not in result["error"]
    reader.close.assert_called_once_with()
    api.connect.return_value.close.assert_called_once_with()


def test_empty_catalog_cannot_establish_visibility(reader):
    reader.__iter__.return_value = []
    assert api.volumes()["result"] is False
