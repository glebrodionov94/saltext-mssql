"""Native backup, restore and verification must not disclose media diagnostics."""

from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_backup_mod as backup

S3 = "s3://store.invalid:9000/lab/nightly/db.bak"
DISK = r"C:\SQL Backups\O'Brien.bak"


@pytest.fixture(params=["backup_database", "restore_database", "verify_backup"])
def operation(request):
    if request.param == "backup_database":
        return lambda path: backup.backup_database("Lab", path)
    if request.param == "restore_database":
        return lambda path: backup.restore_database("Lab", path, confirm=True)
    return backup.verify_backup


@pytest.fixture
def providers(monkeypatch):
    capability = Mock(return_value={"result": True, "s3_backup_supported": True})
    run = Mock(return_value={"result": True, "rowcount": -1})
    monkeypatch.setattr(backup, "capabilities", capability)
    monkeypatch.setattr(backup, "_run", run)
    return capability, run


@pytest.mark.parametrize("media", [
    "https://store.invalid/lab/db.bak?sig=Sentinel",
    S3 + "?X-Amz-Signature=Sentinel",
    S3 + "#Sentinel",
    "s3://user:Sentinel@store.invalid/lab/db.bak",
    "s3://store.invalid:99999/lab/Sentinel.bak",
    "s3://store.invalid/lab/\nSentinel.bak",
    "s3://store.invalid/lab/" + "Sentinel" * 40,
    "//user:Sentinel@store.invalid/lab/db.bak",
    "//store.invalid/lab/db.bak?sig=Sentinel",
    DISK + "?sig=Sentinel",
    DISK + "\x00Sentinel",
    {"token": "Sentinel"},
])
def test_backup_invalid_media_is_private(operation, providers, caplog, media):
    result = operation(media)
    assert result["result"] is False and result["error"]
    assert "Sentinel" not in repr(result) + caplog.text
    for provider in providers:
        provider.assert_not_called()


def test_restore_consent_precedes_media_lookup(providers, caplog):
    result = backup.restore_database("Lab", S3 + "?sig=Sentinel")
    assert result["result"] is False and "confirm=True" in result["error"]
    assert "Sentinel" not in repr(result) + caplog.text
    for provider in providers:
        provider.assert_not_called()


@pytest.mark.parametrize("media", [DISK, S3])
def test_backup_driver_failure_is_private(operation, providers, caplog, media):
    _, run = providers

    def fail(statement, *_):
        raise ValueError("Sentinel " + statement)

    run.side_effect = fail
    result = operation(media)
    run.assert_called_once()
    assert result["result"] is False and result["error"]
    if operation is backup.verify_backup:
        assert result["verified"] is False
    assert "Sentinel" not in repr(result) + caplog.text
    assert ".bak" not in repr(result) + caplog.text


@pytest.mark.parametrize("media,device", [(DISK, "DISK"), (r"\\host\share\db.bak", "DISK"), (S3, "URL")])
def test_backup_valid_media_unchanged(operation, providers, media, device):
    capability, run = providers
    result = operation(media)
    assert result["result"] is True
    assert result.get("destination", result.get("source")) == media
    assert capability.call_count == (device == "URL")
    run.assert_called_once()
    assert device + " = N'" + media.replace("'", "''") + "'" in run.call_args.args[0]


def test_backup_capability_error_is_private(operation, providers, caplog):
    capability, run = providers
    capability.return_value = {"result": False, "error": "Sentinel"}
    result = operation(S3)
    assert result["result"] is False and "S3" in result["error"]
    assert "Sentinel" not in repr(result) + caplog.text
    run.assert_not_called()
