"""Exercise native checksum options without connecting to SQL Server."""

from functools import partial

import pytest

from saltext.mssql.modules import win_mssql_backup_mod as backup


@pytest.fixture
def statements(monkeypatch):
    calls = []
    monkeypatch.setattr(backup, "_run", lambda sql, *_: calls.append(sql) or {})
    return calls


@pytest.fixture(params=[
    partial(backup.backup_database, "Lab", "C:/lab.bak"),
    partial(backup.verify_backup, "C:/lab.bak"),
    partial(backup.restore_database, "Lab", "C:/lab.bak", confirm=True),
], ids=["backup", "verify", "restore"])
def operation(request):
    return request.param


@pytest.mark.parametrize("value", ["False", "True", "", 0, 1, None])
def test_invalid_checksum_rejected_before_sql(operation, statements, value):
    result = operation(checksum=value)
    assert statements == []
    assert result["result"] is False
    assert result["error"] == "checksum must be a boolean"
    if operation.func is backup.verify_backup:
        assert result["verified"] is False


@pytest.mark.parametrize("options", [{}, {"checksum": True}, {"checksum": False}])
def test_checksum_sql(operation, statements, options):
    assert operation(**options)["result"] is True
    (sql,) = statements
    assert ("CHECKSUM" in sql) is options.get("checksum", True)


def test_invalid_checksum_does_not_disclose_unvalidated_media(monkeypatch, caplog):
    monkeypatch.setattr(backup, "capabilities", lambda *_: pytest.fail("unexpected probe"))
    media = "s3://store.invalid/container/test.bak?sig=fixture_marker"
    for result in (
        backup.verify_backup(media, checksum=0),
        backup.backup_database("Lab", media, checksum=None),
        backup.restore_database("Lab", media, checksum="False", confirm=True),
    ):
        assert result["result"] is False
        assert "fixture_marker" not in repr(result) + caplog.text
