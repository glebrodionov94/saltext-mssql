"""Read-only checks, never exercise a key method or open backup media."""

import inspect
from unittest.mock import patch

import pytest

from saltext.mssql.modules import win_mssql_rs_keys_mod as api
from saltext.mssql.utils import _rs_catalog_provider


@pytest.fixture
def probe():
    row = {
        "name": "SSRS",
        "native": True,
        "provider": 15,
        "initialized": True,
        "installation": True,
        "database": "ReportServer",
        "machine": "LAB",
        "server": "LAB",
        "logon_type": 2,
        "query_timeout": 30,
        "logon_timeout": 15,
        "methods": [
            "BackupEncryptionKey",
            "ReencryptSecureInformation",
            "RestoreEncryptionKey",
            "SetDatabaseConnection",
        ],
        "KeyFile": "SENTINEL",
        "ExtendedErrors": ["SENTINEL"],
    }
    with patch.object(_rs_catalog_provider, "_read", return_value=row) as read:
        yield read


def test_local_backup_review(probe):
    with patch.object(api, "_is_windows", return_value=True):
        assert api.__virtual__() == "win_mssql_rs_keys"
    with patch.object(api, "_is_windows", return_value=False):
        assert api.__virtual__()[0] is False
    assert list(inspect.signature(api.plan).parameters) == ["action", "name"]
    assert "win_mssql_rs_keys.plan" in api.plan.__doc__
    result = api.plan("backup", name="ssrs")
    assert result["result"] is True and result["read_only"] is True
    assert result["changes"] == result["proposed"] == {}
    assert result["advertised_methods"] == [
        "BackupEncryptionKey", "ReencryptSecureInformation", "RestoreEncryptionKey"
    ]
    assert result["required_methods"] == ["BackupEncryptionKey"]
    assert "SENTINEL" not in str(result)
    assert "ACL" in str(result["manual_checks"])
    assert "restore" in str(result["manual_checks"]).lower()
    probe.assert_called_once_with("SSRS")


@pytest.mark.parametrize(
    "metadata,reason",
    [
        ({"database": None, "server": None, "initialized": False}, "binding"),
        ({"initialized": False}, "initialization"),
        ({"logon_type": 0}, "service"),
        ({"logon_type": 1}, "service"),
    ],
)
def test_backup_prerequisites(probe, metadata, reason):
    probe.return_value.update(metadata)
    result = api.plan("backup")
    assert result["result"] is False and reason in str(result["blockers"])
    assert result["changes"] == {} and "SENTINEL" not in str(result)


@pytest.mark.parametrize("metadata", [{"native": False}, {"server": "REMOTE"}, {"name": "PBIRS"}])
def test_unsupported_binding_or_wrong_provider(probe, metadata):
    probe.return_value.update(metadata)
    report = api.plan("backup")
    assert report["result"] is False and "catalog" not in report
    assert "SENTINEL" not in str(report)


def test_missing_method_and_sanitized_error(probe, caplog):
    probe.return_value.update(methods=["RestoreEncryptionKey"])
    result = api.plan("backup")
    assert result["result"] is False and result["missing_methods"] == ["BackupEncryptionKey"]
    probe.side_effect = PermissionError("SENTINEL")
    failure = api.plan("backup")
    assert failure["result"] is False and failure["changes"] == {}
    assert "SENTINEL" not in str(failure) + caplog.text


@pytest.mark.parametrize(
    "action,required,phrase",
    [
        ("rotate", ["BackupEncryptionKey", "ReencryptSecureInformation"], "scale-out"),
        ("restore", ["RestoreEncryptionKey"], "overwrite"),
    ],
)
def test_recovery_and_rotation_reviews_are_advisory(probe, action, required, phrase):
    probe.return_value.update(name="PBIRS")
    result = api.plan(action, name="PBIRS")
    assert result["result"] is True and result["read_only"] is True
    assert result["required_methods"] == required
    assert result["changes"] == result["proposed"] == {}
    checks = str(result["manual_checks"]).lower()
    assert phrase in checks and "backup" in checks and "consent" in checks
    assert "SENTINEL" not in str(result)
    assert api.plan(action, name="PBIRS") == result
    assert probe.call_count == 2
    probe.return_value.update(initialized=False)
    assert api.plan(action, name="PBIRS")["result"] is False


def test_rotation_requires_backup_interface_too(probe):
    probe.return_value.update(methods=["ReencryptSecureInformation"])
    report = api.plan("rotate")
    assert report["result"] is False and report["missing_methods"] == ["BackupEncryptionKey"]


@pytest.mark.parametrize(
    "action,reason",
    [
        ("remove_key", "registration"),
        ("remove_encrypted_information", "subscription"),
        ("SENTINEL", "Select"),
        ([], "Select"),
        (None, "Select"),
    ],
)
def test_destructive_or_unknown_actions_are_never_dispatched(probe, action, reason):
    result = api.plan(action)
    assert result["result"] is False and reason in result["error"]
    assert result["changes"] == {} and "SENTINEL" not in str(result)
    probe.assert_not_called()


def test_no_apply_or_secret_parameters(probe):
    for key in ("confirm", "password", "key_file", "key", "path", "server", "test"):
        with pytest.raises(TypeError):
            api.plan("backup", **{key: "SENTINEL"})
    assert api.plan("restore", name="REMOTE")["result"] is False
    probe.assert_not_called()
