"""Exercise VERIFYONLY through the native executor with no SQL Server connection."""

from unittest.mock import Mock, call

import pytest

from saltext.mssql.modules import win_mssql_backup_mod as backup

DISK = "C:/Lab/O'Brien.bak"
VERIFY = "RESTORE VERIFYONLY FROM DISK = N'C:/Lab/O''Brien.bak' WITH CHECKSUM"
S3 = "s3://store.invalid/lab/".ljust(255, "a") + ".bak"


@pytest.fixture
def driver(monkeypatch):
    def header(conn, sql):
        assert sql.startswith("RESTORE HEADERONLY FROM ")
        return [{"Position": 1}]

    monkeypatch.setattr(backup._restore, "_query", header)
    info = Mock()
    info.return_value = {
        "result": True,
        "server": {"product_version": "16.0.1000.6", "edition": "Standard Edition"},
    }
    monkeypatch.setattr(backup, "__salt__", {"win_mssql.server_info": info}, raising=False)
    monkeypatch.setattr(backup, "__pillar__", {}, raising=False)
    cursor = Mock(spec_set=["execute", "nextset", "rowcount", "close"])
    cursor.nextset.side_effect = [True, None]
    cursor.rowcount = -1
    conn = Mock(spec_set=["timeout", "cursor", "close"])
    conn.timeout = None
    timeouts = []

    def open_cursor():
        timeouts.append(conn.timeout)
        return cursor

    conn.cursor.side_effect = open_cursor
    connect = Mock(return_value=conn)
    monkeypatch.setattr(backup, "connect", connect)
    return info, connect, cursor, timeouts


def test_verify_backup_disk(driver):
    info, connect, cursor, timeouts = driver
    result = backup.verify_backup(DISK)
    assert result["result"] is result["verified"] is True
    assert result == {"result": True, "verified": True, "source": DISK, "rowcount": -1}
    info.assert_not_called()
    connect.assert_called_once_with("MSSQLSERVER", {}, 30, "master")
    assert timeouts == [0]
    assert cursor.mock_calls == [call.execute(VERIFY), call.nextset(), call.nextset(), call.close()]
    connect.return_value.close.assert_called_once_with()


@pytest.mark.parametrize("stage", ["execute", "deferred"])
def test_verify_backup_sql_failure(driver, stage):
    info, connect, cursor, timeouts = driver
    error = RuntimeError("Invalid backup checksum")
    if stage == "execute":
        cursor.execute.side_effect = error
    else:
        cursor.nextset.side_effect = [True, error]

    result = backup.verify_backup(DISK, instance_name="LAB", timeout=60)
    assert result["result"] is result["verified"] is False
    assert result == {"result": False, "verified": False, "error": "Native backup verification failed"}
    info.assert_not_called()
    connect.assert_called_once_with("LAB", {}, 30, "master")
    assert timeouts == [60]
    drain = [] if stage == "execute" else [call.nextset(), call.nextset()]
    assert cursor.mock_calls == [call.execute(VERIFY), *drain, call.close()]
    connect.return_value.close.assert_called_once_with()


@pytest.mark.parametrize(
    "source, reason",
    [(None, "non-empty"), ("  ", "non-empty"), ("lab.bak", "absolute"), ("C:lab.bak", "absolute")],
)
def test_verify_backup_invalid_source(driver, source, reason):
    info, connect, _, _ = driver
    result = backup.verify_backup(source)
    assert result["result"] is False and result["verified"] is False
    assert "source" not in result and reason in result["error"]
    info.assert_not_called()
    connect.assert_not_called()


def test_verify_backup_s3_limit_without_checksum(driver):
    info, connect, cursor, timeouts = driver
    assert len(S3) == 259
    result = backup.verify_backup(S3, instance_name="LAB", checksum=False, timeout=1)
    assert result["result"] is result["verified"] is True
    assert result == {"result": True, "verified": True, "source": S3, "rowcount": -1}
    info.assert_called_once_with("LAB")
    connect.assert_called_once_with("LAB", {}, 30, "master")
    assert timeouts == [1]
    cursor.execute.assert_called_once_with(f"RESTORE VERIFYONLY FROM URL = N'{S3}'")
    cursor.close.assert_called_once_with()
    connect.return_value.close.assert_called_once_with()


@pytest.mark.parametrize(
    "version, edition, source, reason",
    [
        ("16.0", "Standard", S3 + "x", "259"),
        ("15.0", "Standard", S3, "2022"),
        ("16.0", "Express", S3, "Express"),
        (None, None, S3, "metadata unavailable"),
    ],
    ids=["too-long", "pre-2022", "express", "no-metadata"],
)
def test_verify_backup_s3_refused(driver, version, edition, source, reason):
    info, connect, _, _ = driver
    info.return_value = {
        "result": version is not None,
        "server": {"product_version": version, "edition": edition},
    }
    result = backup.verify_backup(source, instance_name="LAB")
    assert result["result"] is False and result["verified"] is False
    assert "source" not in result
    if reason == "259":
        assert reason in result["error"]
        info.assert_not_called()
    else:
        expected = "Unable to detect S3 capability" if version is None else "Native S3 backup is unsupported"
        assert result["error"] == expected
        info.assert_called_once_with("LAB")
    connect.assert_not_called()