"""Offline checks for tempdb catalog inventory."""

import json
from unittest.mock import MagicMock

import pytest

from saltext.mssql.modules import win_mssql_tempdb_mod as mod


@pytest.fixture
def catalog(monkeypatch):
    monkeypatch.setattr(mod, "__pillar__", {}, raising=False)
    connect = MagicMock()
    monkeypatch.setattr(mod, "connect", connect)
    cursor = connect.return_value.cursor.return_value
    columns = "file_id name type_desc physical_name configured current_pages growth is_percent_growth max_size used_pages"
    cursor.description = [(key,) for key in columns.split()]
    cursor.rowcount = -1
    cursor.__iter__.return_value = [
        (1, "tempdev", "ROWS", "D:/temp.mdf", 128, 256, 64, False, -1, 96),
        (2, "templog", "LOG", "D:/temp.ldf", 256, 320, 10, True, 512, None),
    ]
    return connect, cursor


def test_catalog_sizes_and_units(catalog):
    connect, cursor = catalog
    result = mod.info(instance_name="LAB")
    connect.assert_called_once_with("LAB", {}, 15, "tempdb")
    cursor.execute.assert_called_once()
    sql = " ".join(cursor.execute.call_args.args[0].lower().split())
    assert sql.startswith("select ") and ";" not in sql
    assert "from tempdb.sys.database_files as f" in sql and "left join sys.master_files" in sql
    assert "m.database_id = db_id()" in sql and "m.file_id = f.file_id" in sql
    assert "m.size as configured" in sql and "f.size as current_pages" in sql
    assert "fileproperty(f.name, 'spaceused')" in sql
    cursor.close.assert_called_once()
    connect.return_value.close.assert_called_once()
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    assert result["result"] is True
    data, log = result["item"]["state"]["files"]
    assert data == {
        "file_id": 1, "name": "tempdev", "type": "data", "path": "D:/temp.mdf",
        "configured_size_mb": 1, "current_size_mb": 2, "growth_mb": 0.5,
        "growth_percent": None, "max_size_mb": "unlimited", "used_mb": 0.75,
    }
    assert log["growth_percent"] == 10 and log["growth_mb"] is None
    assert log["max_size_mb"] == 4 and log["used_mb"] is None
    assert result["item"]["state"]["totals"] == {
        "configured_size_mb": 3, "current_size_mb": 4.5, "data_used_mb": 0.75,
        "data_size_mb": 2, "log_size_mb": 2.5,
    }


@pytest.mark.parametrize("problem", ["empty", "partial", "hidden", "denied", "login"])
def test_no_partial_inventory_or_driver_diagnostics(catalog, problem):
    connect, cursor = catalog
    rows = cursor.__iter__.return_value
    if problem == "empty":
        rows.clear()
    elif problem == "partial":
        rows.pop()
    elif problem == "hidden":
        rows[0] = (*rows[0][:4], None, *rows[0][5:])
    elif problem == "denied":
        cursor.execute.side_effect = PermissionError("secret")
    else:
        connect.side_effect = RuntimeError("secret")
    result = mod.info()
    connect.assert_called_once_with("MSSQLSERVER", {}, 15, "tempdb")
    assert result["result"] is False and set(result) == {"result", "error"}
    assert "secret" not in result["error"] and "access" in result["error"]
    if problem != "login":
        cursor.close.assert_called_once()
        connect.return_value.close.assert_called_once()


def test_unknown_usage_does_not_undercount(catalog):
    _, cursor = catalog
    cursor.__iter__.return_value.append(
        (3, "temp2", "ROWS", "D:/temp2.ndf", 128, 128, 0, False, 0, None)
    )
    result = mod.info()
    cursor.execute.assert_called_once()
    assert result["item"]["state"]["totals"]["data_used_mb"] is None
    assert result["item"]["state"]["totals"]["data_size_mb"] == 3
    assert result["item"]["state"]["files"][2]["max_size_mb"] == result["item"]["state"]["files"][2]["growth_mb"] == 0
