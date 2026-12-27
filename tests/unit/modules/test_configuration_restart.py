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


@pytest.mark.parametrize("dynamic,active,pending", [
    (True, 16, False), (False, 16, True), (False, 0, False), (True, 0, False),
])
def test_effective_value(monkeypatch, dynamic, active, pending):
    monkeypatch.setattr(cfg, "option_info", lambda *_: row(0, active, dynamic))
    result = cfg.set_option(NAME, 0, confirm=True)
    assert result["result"] and result["pending_restart"] is pending
    assert (result["value"], result["value_in_use"]) == (0, active)


@pytest.mark.parametrize("dynamic", [True, False])
def test_managed_restart_comment(monkeypatch, dynamic):
    reads = iter([row(32, 32, dynamic), row(32, 32, dynamic), row(0, 16, dynamic)])

    def info(name, instance):
        if name == "show advanced options":
            return row(1, 1, True)
        return next(reads)

    monkeypatch.setattr(cfg, "option_info", info)
    monkeypatch.setattr(cfg, "_write", lambda *_: None)
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    monkeypatch.setattr(state, "__salt__", {
        "win_mssql_configuration.option_info": info,
        "win_mssql_configuration.set_option": cfg.set_option,
    }, raising=False)
    result = state.managed(NAME, 0)
    assert result["result"]
    assert ("restart required" in result["comment"]) is not dynamic

