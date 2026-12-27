"""Check restore SQL without connecting to SQL Server."""

import pytest

from saltext.mssql.modules import win_mssql_backup_mod as backup


@pytest.fixture
def statements(monkeypatch):
    calls = []
    monkeypatch.setattr(backup, "_run", lambda sql, *_: calls.append(sql) or {})
    return calls


@pytest.mark.parametrize("options", [
    {"replace": "False"}, {}, {"confirm": False}, {"replace": True},
    {"confirm": True, "restore_type": "log", "replace": True},
    {"confirm": True, "restore_type": "differential", "replace": True},
])
def test_refused_restore(statements, options):
    result = backup.restore_database("Lab", "C:/lab.bak", **options)
    assert statements == []
    assert result["result"] is False


@pytest.mark.parametrize("flag", ["confirm", "replace", "no_recovery", "checksum"])
@pytest.mark.parametrize("value", ["False", "True", 0, 1, None])
def test_invalid_flags(statements, flag, value):
    options = {"confirm": True, "replace": True, flag: value}
    result = backup.restore_database("Lab", "C:/lab.bak", **options)
    assert result["result"] is False
    assert statements == []


@pytest.mark.parametrize("options", [{}, {"replace": False}, {"replace": True}])
def test_full_restore_sql(statements, options):
    result = backup.restore_database("Lab", "C:/lab.bak", confirm=True, **options)
    assert result["result"] is True
    (sql,) = statements
    assert ("WITH REPLACE" in sql) is options.get("replace", False)
    assert "CHECKSUM" in sql and "NORECOVERY" not in sql

