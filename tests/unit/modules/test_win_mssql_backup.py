"""Unit tests for native SQL Server backup capability checks."""
from __future__ import annotations
import saltext.mssql.modules.win_mssql_backup_mod as module

def test_s3_not_supported_before_sql_server_2022(monkeypatch):
    monkeypatch.setattr(module, "__salt__", {
        "win_mssql.server_info": lambda name: {
            "result": True, "server": {"product_version": "15.0.2000.5", "edition": "Standard Edition", "engine_edition": 2}
        }
    }, raising=False)
    result = module.capabilities()
    assert result["s3_backup_supported"] is False
    assert "2022" in result["reason"]

def test_s3_not_supported_for_express(monkeypatch):
    monkeypatch.setattr(module, "__salt__", {
        "win_mssql.server_info": lambda name: {
            "result": True, "server": {"product_version": "16.0.1000.6", "edition": "Express Edition", "engine_edition": 4}
        }
    }, raising=False)
    result = module.capabilities()
    assert result["s3_backup_supported"] is False
    assert "Express" in result["reason"]

def test_s3_supported_for_sql_server_2022_standard(monkeypatch):
    monkeypatch.setattr(module, "__salt__", {
        "win_mssql.server_info": lambda name: {
            "result": True, "server": {"product_version": "16.0.1000.6", "edition": "Standard Edition", "engine_edition": 2}
        }
    }, raising=False)
    assert module.capabilities()["s3_backup_supported"] is True

def test_s3_url_length_is_checked(monkeypatch):
    monkeypatch.setattr(module, "capabilities", lambda instance_name: {
        "result": True, "s3_backup_supported": True
    })
    try:
        module._device("s3://" + "a" * 260, "MSSQLSERVER")
    except ValueError as exc:
        assert "259" in str(exc)
    else:
        raise AssertionError("Expected URL length validation")
