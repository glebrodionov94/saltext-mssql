"""Configuration reads must not expose provider diagnostics (#110)."""
from unittest.mock import Mock

import pytest

import saltext.mssql.modules.win_mssql_configuration_mod as cfg
import saltext.mssql.states.win_mssql_configuration_mod as state

SECRET = "PWD=configuration-sentinel"
TARGET = "remote access"


@pytest.mark.parametrize("stage", ["connect", "query", "close"])
@pytest.mark.parametrize("operation", ["options", "option_info", "set_option", "guard"])
def test_provider_error_is_private(monkeypatch, operation, stage):
    conn = Mock()
    connect = Mock(return_value=conn)
    query = Mock(return_value={"rows": []})
    source = {"connect": connect, "query": query, "close": conn.close}[stage]
    source.side_effect = ValueError(SECRET)
    monkeypatch.setattr(cfg, "__pillar__", {}, raising=False)
    monkeypatch.setattr(cfg, "connect", connect)
    monkeypatch.setattr(cfg, "execute_query", query)
    if operation == "guard":
        info = {"result": True, "exists": True, "option": _option(TARGET)}
        monkeypatch.setattr(cfg, "_read_option", Mock(return_value=info))
    if operation in ("set_option", "guard"):
        result = cfg.set_option(TARGET, 1, confirm=True)
    elif operation == "options":
        result = cfg.options()
    else:
        result = cfg.option_info(TARGET)
    source.assert_called_once()
    conn.cursor.assert_not_called()
    if stage != "connect":
        conn.close.assert_called_once()
    assert result["result"] is False and result["error"]
    assert SECRET not in repr(result)


def _option(name, active=0, advanced=False):
    return {"name": name, "value": 0, "value_in_use": active, "minimum": 0,
            "maximum": 1, "is_dynamic": True, "is_advanced": advanced}


def _loader(monkeypatch, reader, preview):
    writer = Mock()
    monkeypatch.setattr(cfg, "_read_option", reader)
    monkeypatch.setattr(cfg, "_write", writer)
    monkeypatch.setattr(state, "__salt__", {"win_mssql_configuration.set_option": cfg.set_option}, raising=False)
    monkeypatch.setattr(state, "__opts__", {"test": preview}, raising=False)
    return writer


@pytest.mark.parametrize("preview", [True, False])
@pytest.mark.parametrize("advanced", [True, False])
@pytest.mark.parametrize("raises", [True, False])
def test_state_read_failure(monkeypatch, preview, advanced, raises):
    failure = ValueError(SECRET) if raises else {"result": False, "error": SECRET}
    target = {"result": True, "exists": True, "option": _option(TARGET, advanced=True)}
    reader = Mock(side_effect=[target, failure] if advanced else [failure])
    writer = _loader(monkeypatch, reader, preview)
    result = state.managed(TARGET, 1)
    reader.assert_called_with("show advanced options" if advanced else TARGET, "MSSQLSERVER")
    writer.assert_not_called()
    assert result["result"] is False and not result["changes"]
    assert SECRET not in repr(result)
    assert "configuration" in result["comment"]


@pytest.mark.parametrize("preview", [True, False])
def test_pending_configuration_is_not_a_read_error(monkeypatch, preview):
    conn = Mock()
    rows = [_option(TARGET), _option("other", active=1)]
    monkeypatch.setattr(cfg, "__pillar__", {}, raising=False)
    monkeypatch.setattr(cfg, "connect", Mock(return_value=conn))
    monkeypatch.setattr(cfg, "execute_query", Mock(return_value={"rows": rows}))
    writer = _loader(monkeypatch, cfg._read_option, preview)
    assert cfg.option_info(TARGET)["pending_options"] == {"other": (0, 1)}
    assert "other" in cfg.set_option(TARGET, 1, confirm=True)["error"]["message"]
    result = state.managed(TARGET, 1)
    assert result["result"] is False and not result["changes"]
    assert "other" in result["comment"]
    assert state.managed(TARGET, 0)["result"] is True
    writer.assert_not_called()
    conn.cursor.assert_not_called()
