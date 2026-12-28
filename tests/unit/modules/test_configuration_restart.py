"""A different effective value is not always a pending restart."""

import pytest

from saltext.mssql.modules import win_mssql_configuration_mod as cfg
from saltext.mssql.states import win_mssql_configuration_mod as state

NAME = "min server memory (MB)"


def row(value, active, dynamic):
    return {"result": True, "exists": True, "option": {
        "name": NAME, "minimum": 0, "maximum": 1024, "is_advanced": True,
        "value": value, "value_in_use": active, "is_dynamic": dynamic,
    }}


def test_unknown_active_value_is_not_restart_evidence(monkeypatch):
    writes = []
    monkeypatch.setattr(cfg, "_read_option", lambda *_: row(0, None, False))
    monkeypatch.setattr(cfg, "_write", lambda *args: writes.append(args))
    result = cfg.set_option(NAME, 0, confirm=True)
    assert result["result"] is False and result["changes"] == {}
    assert "pending_restart" not in result and not writes


@pytest.mark.parametrize("dynamic,active,pending", [
    (True, 16, False), (False, 16, True), (False, 0, False), (True, 0, False),
])
def test_effective_value(monkeypatch, dynamic, active, pending):
    monkeypatch.setattr(cfg, "_read_option", lambda *_: row(0, active, dynamic))
    result = cfg.set_option(NAME, 0, confirm=True)
    assert result["result"] and result["pending_restart"] is pending
    assert (result["value"], result["value_in_use"]) == (0, active)


@pytest.mark.parametrize("dynamic", [True, False])
def test_managed_restart_comment(monkeypatch, dynamic):
    current = row(32, 32, dynamic)
    writes = []

    def info(name, instance):
        if name == "show advanced options":
            flag = row(1, 1, True)
            flag["option"]["name"] = name
            return flag
        return current

    def write(instance, option, value):
        writes.append((instance, value))
        current["option"].update(value=value, value_in_use=16)

    monkeypatch.setattr(cfg, "_read_option", info)
    monkeypatch.setattr(cfg, "_write", write)
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    monkeypatch.setattr(state, "__salt__", {
        "win_mssql_configuration.option_info": info,
        "win_mssql_configuration.set_option": cfg.set_option,
    }, raising=False)
    for preview, expected, changed in ((True, None, True), (False, True, True), (False, True, False)):
        monkeypatch.setitem(state.__opts__, "test", preview)
        result = state.managed(NAME, 0, instance_name="DIST")
        assert result["result"] is expected and bool(result["changes"]) is changed
        assert ("restart required" in result["comment"]) is not dynamic
        if not dynamic:
            assert "DIST" in result["comment"]
        assert writes == ([] if preview else [("DIST", 0)])
