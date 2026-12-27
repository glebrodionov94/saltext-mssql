"""Exercise immediate restore through the connection boundary, without SQL Server."""

from unittest.mock import MagicMock

import pytest

from saltext.mssql.modules import win_mssql_backup_mod as backup


@pytest.fixture
def catalog(monkeypatch):
    row = dict(admin=1, name="Lab", database_id=7, source_database_id=None,
               state_desc="ONLINE", dependents=0)
    conn = MagicMock()
    read, write = MagicMock(), MagicMock()
    read.description = [(key,) for key in row]
    read.__iter__.side_effect = lambda: iter([tuple(row.values())])
    read.nextset.return_value = write.nextset.return_value = False
    write.rowcount = -1
    conn.cursor.side_effect = [read, write]
    monkeypatch.setattr(backup, "__pillar__", {}, raising=False)
    monkeypatch.setattr(backup, "connect", lambda *_: conn)
    return row, conn, read, write


def test_dependent_snapshot_blocks_replacement(catalog):
    row, conn, read, write = catalog
    row["dependents"] = 1
    result = backup.restore_database("Lab", "C:/lab.bak", confirm=True, replace=True)
    assert result["result"] is False
    assert "snapshot" in result["error"]
    sql, args = read.execute.call_args.args
    assert "s.source_database_id = d.database_id" in sql and args == ("Lab",)
    write.execute.assert_not_called()
    conn.close.assert_called_once()


@pytest.mark.parametrize("options,metadata", [
    ({}, {}),
    ({"replace": True}, {"source_database_id": 6}),
    ({"replace": True}, {"database_id": 1}),
    ({"replace": True}, {"name": "LAB"}),
    ({"replace": True}, {"name": None, "database_id": None, "state_desc": None}),
    ({"restore_type": "differential"}, {}),
    ({"restore_type": "log"}, {}),
])
def test_unsafe_target_never_reaches_restore(catalog, options, metadata):
    row, _, read, write = catalog
    row.update(metadata)
    result = backup.restore_database("Lab", "C:/lab.bak", confirm=True, **options)
    assert result["result"] is False
    assert read.execute.call_args.args[0].strip().startswith("SELECT")
    write.execute.assert_not_called()


@pytest.mark.parametrize("name", ["master", "MSDB", "Lab ", "x" * 129, "Lab\nCopy"])
def test_ambiguous_or_reserved_name_rejected_before_connection(catalog, name):
    _, conn, _, _ = catalog
    result = backup.restore_database(name, "C:/lab.bak", confirm=True, replace=True)
    assert result["result"] is False
    conn.cursor.assert_not_called()


@pytest.mark.parametrize("kind,replace,state", [
    ("full", False, None), ("full", True, "ONLINE"),
    ("differential", False, "RESTORING"), ("log", False, "RESTORING"),
])
def test_allowed_restore(catalog, kind, replace, state):
    row, conn, read, write = catalog
    row["state_desc"] = state
    if state is None:
        row.update(database_id=None, name=None)
    result = backup.restore_database("Lab", "C:/lab.bak", confirm=True,
                                     restore_type=kind, replace=replace)
    assert result["result"] is True
    assert "IS_SRVROLEMEMBER('sysadmin')" in read.execute.call_args.args[0]
    write.execute.assert_called_once()
    sql, = write.execute.call_args.args
    assert sql.startswith("RESTORE LOG [Lab]" if kind == "log" else "RESTORE DATABASE [Lab]")
    assert ("WITH REPLACE" in sql) is replace
    conn.close.assert_called_once()


@pytest.mark.parametrize("metadata", [
    {"admin": None}, {"admin": False}, {"admin": True}, {"admin": 0},
    {"dependents": None}, {"dependents": False}, {"dependents": "0"},
])
def test_unknown_visibility_or_count_blocks_restore(catalog, metadata):
    row, _, _, write = catalog
    row.update(metadata)
    result = backup.restore_database("Lab", "C:/lab.bak", confirm=True, replace=True)
    assert result["result"] is False
    write.execute.assert_not_called()


@pytest.mark.parametrize("count", [0, 2])
def test_ambiguous_catalog_response_is_not_vacancy(catalog, count):
    row, _, read, write = catalog
    row.update(database_id=None, name=None, state_desc=None)
    read.__iter__.side_effect = lambda: iter([tuple(row.values())] * count)
    result = backup.restore_database("Lab", "C:/lab.bak", confirm=True)
    assert result["result"] is False
    write.execute.assert_not_called()


def test_deferred_catalog_error_is_private(catalog, caplog):
    _, conn, read, write = catalog
    read.nextset.side_effect = RuntimeError("Sentinel")
    result = backup.restore_database("Lab", "C:/lab.bak", confirm=True, replace=True)
    assert result["result"] is False
    assert "Sentinel" not in repr(result) + caplog.text
    write.execute.assert_not_called()
    conn.close.assert_called_once()
