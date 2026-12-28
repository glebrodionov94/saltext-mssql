"""Offline settings state contracts."""
from copy import deepcopy
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_configuration_mod as cfg
from saltext.mssql.states import win_mssql_configuration_mod as state

MIN = "min server memory (MB)"
MAX = "max server memory (MB)"
FLAG = "show advanced options"
STATIC = "remote access"


def row(name, value, dynamic=True, advanced=False):
    return dict(name=name, value=value, value_in_use=value, minimum=0, maximum=65535,
                is_dynamic=dynamic, is_advanced=advanced)


@pytest.fixture
def catalog(monkeypatch):
    rows = {r["name"]: r for r in [row(MIN, 512, advanced=True), row(MAX, 2048, advanced=True),
                                   row(FLAG, 0), row(STATIC, 1, False), row("cost", 5)]}
    read = Mock(side_effect=lambda instance_name: {"result": True, "options": deepcopy(list(rows.values()))})

    def apply(name, value, instance_name, confirm):
        assert confirm is True
        target = rows[name]
        changes = {"value": {"old": target["value"], "new": value}}
        target["value"] = value
        if target["is_dynamic"]:
            target["value_in_use"] = value
        return {"status": "applied", "result": True, "changes": changes, "pending_restart": not target["is_dynamic"]}

    write = Mock(side_effect=apply)
    monkeypatch.setattr(cfg, "_options", read)
    monkeypatch.setattr(cfg, "set_option", write)
    monkeypatch.setattr(state, "__salt__", {"win_mssql_configuration.settings": cfg.settings}, raising=False)
    monkeypatch.setattr(state, "__opts__", {"test": False}, raising=False)
    return rows, read, write


def test_preview(catalog):
    _, read, write = catalog
    state.__opts__["test"] = True
    options = {"COST": "+7", MIN: 1024, STATIC: 1}
    result = state.settings("label", options, "LAB")
    assert result["name"] == "label" and result["result"] is None
    assert result["changes"] == {"cost": {"old": 5, "new": 7}, MIN: {"old": 512, "new": 1024}}
    assert options == {"COST": "+7", MIN: 1024, STATIC: 1}
    read.assert_called_once_with(instance_name="LAB")
    write.assert_not_called()


@pytest.mark.parametrize("options, order", [
    ({STATIC: 0, MIN: 3000, MAX: 4000}, [MAX, MIN, STATIC]),
    ({MAX: 400, MIN: 128}, [MIN, MAX]),
])
def test_apply_repeat(catalog, options, order):
    rows, read, write = catalog
    result = state.settings("label", options, "LAB")
    assert result["result"] is True
    assert list(result["changes"]) == order
    assert [call.args[0] for call in write.call_args_list] == order
    assert all(call.kwargs == {"confirm": True, "instance_name": "LAB"} for call in write.call_args_list)
    assert read.call_count == 2
    write.reset_mock()
    repeat = state.settings("label", options, "LAB")
    assert repeat["result"] is True and not repeat["changes"]
    for ret in (result, repeat):
        assert ("restart required" in ret["comment"]) == (STATIC in options)
    assert read.call_count == 3
    write.assert_not_called()
    if STATIC not in options:
        rows[MAX].update(value=500, value_in_use=500)
        assert state.settings("label", options)["result"] is True
        write.assert_called_once_with(MAX, 400, instance_name="MSSQLSERVER", confirm=True)


@pytest.mark.parametrize("options", [None, {}, [], {"cost": 6, "COST": 7}, {"cost": 6, "bad": 2},
                                     {"cost": 6, MIN: True}, {"cost": 6, MIN: 65536},
                                     {"cost": 6, MAX: 500}, {"cost": 6, MIN: 3000},
                                     {"cost": 6, MIN: 900, MAX: 800}])
@pytest.mark.parametrize("preview", [False, True])
def test_invalid_map(catalog, options, preview):
    _, _, write = catalog
    state.__opts__["test"] = preview
    ret = state.settings("label", options)
    assert ret["result"] is False and not ret["changes"]
    write.assert_not_called()


def test_multiple_restart_writes_blocked(catalog):
    rows, _, write = catalog
    rows["cost"]["is_dynamic"] = False
    state.__opts__["test"] = True
    assert state.settings("label", {STATIC: 0, "cost": 7})["result"] is False
    write.assert_not_called()


@pytest.mark.parametrize("value", [None, 0, 1, "False"])
def test_strict_preview(catalog, value):
    _, read, write = catalog
    state.__opts__["test"] = value
    assert state.settings("label", {"cost": 7})["result"] is False
    read.assert_not_called()
    write.assert_not_called()


@pytest.mark.parametrize("pending", [STATIC, FLAG, "cost"])
def test_pending_blocks_whole_batch(catalog, pending):
    rows, _, write = catalog
    rows[pending]["value_in_use"] = 1 - rows[pending]["value"] if pending != "cost" else 4
    for preview in (True, False):
        state.__opts__["test"] = preview
        assert state.settings("label", {MIN: 1024, "cost": 6})["result"] is False
        assert state.settings("label", {MIN: 512})["result"] is True
    write.assert_not_called()


def test_memory_defaults_and_hidden_pending_target(catalog):
    rows, _, write = catalog
    rows[MAX].update(value=0, value_in_use=2147483647, minimum=128)
    rows[MIN].update(value=0, value_in_use=16)
    assert state.settings("label", {MIN: 0, "cost": 5})["result"] is True
    rows["cost"].update(is_advanced=True, value_in_use=4)
    assert state.settings("label", {"cost": 7})["result"] is False
    write.assert_not_called()


@pytest.mark.parametrize("response", [ValueError("secret"), {"result": False, "error": "secret"},
                                      {"result": True, "options": [row("cost", 5), row("COST", 5)]},
                                      {"result": True, "options": [row("cost", 5), row("bad", None)]}])
def test_read_errors(catalog, response):
    _, read, write = catalog
    read.side_effect = [response]
    result = state.settings("label", {"cost": 6})
    assert result["result"] is False and "secret" not in str(result)
    write.assert_not_called()


def test_partial_cleanup_failure(catalog):
    _, _, write = catalog
    write.side_effect = [
        {"status": "applied", "result": True, "changes": {"value": {"old": 5, "new": 6}}},
        {"status": "partial", "result": False, "error": "secret", "manual_intervention_required": True,
         "name": FLAG, "value": 1, "value_in_use": 1, "is_dynamic": True, "cleanup_error": "secret",
         "changes": {"value": {"old": 0, "new": 1}}},
    ]
    result = state.settings("label", {"cost": 6, FLAG: 1, STATIC: 0})
    assert result["result"] is False and "secret" not in str(result)
    assert "inspect" in result["comment"]
    assert result["changes"] == {"cost": {"old": 5, "new": 6}, FLAG: {"old": 0, "new": 1}}
    assert write.call_count == 2


@pytest.mark.parametrize("drift", [{"value": 4}, {"value_in_use": 4}])
def test_verify_even_unchanged_options(catalog, drift):
    rows, read, write = catalog
    original = write.side_effect

    def apply(*args, **kwargs):
        rows["cost"].update(drift)
        return original(*args, **kwargs)

    write.side_effect = apply
    result = state.settings("label", {"cost": 5, MIN: 1024})
    assert result["result"] is False and MIN in result["changes"]
    assert read.call_count == 2 and write.call_count == 1


def test_restart_uses_final_active_value(catalog):
    rows, read, _ = catalog
    state.__opts__["test"] = True
    options = {STATIC: 0}
    assert "restart required" in state.settings("label", options)["comment"]
    state.__opts__["test"] = False
    final = deepcopy(rows)
    final[STATIC].update(value=0, value_in_use=0)
    read.side_effect = [{"result": True, "options": list(r.values())} for r in (rows, final)]
    result = state.settings("label", options)
    assert result["result"] is True and "restart" not in result["comment"]


def test_failed_final_read_preserves_changes(catalog):
    rows, read, write = catalog
    read.side_effect = [{"result": True, "options": deepcopy(list(rows.values()))}, ValueError("secret")]
    result = state.settings("label", {"cost": 6})
    assert result["result"] is False and "secret" not in str(result)
    assert result["changes"] == {"cost": {"old": 5, "new": 6}}
    assert write.call_count == 1


def test_flag_active_change(catalog):
    rows, _, write = catalog
    rows[FLAG]["value_in_use"] = 1
    state.__opts__["test"] = True
    result = state.settings("label", {FLAG: 0})
    assert result["result"] is None and result["changes"][FLAG] == {"old": 1, "new": 0}
    write.assert_not_called()


def test_failed_provider_stops_without_retry(catalog):
    _, _, write = catalog
    write.side_effect = [ValueError("secret")]
    result = state.settings("label", {"cost": 6, STATIC: 0})
    assert result["result"] is False and not result["changes"] and "secret" not in str(result)
    assert write.call_count == 1


def test_activation_metadata(catalog):
    rows, _, write = catalog
    rows[STATIC].update(is_dynamic=0, is_advanced=0)
    for test, phase in [(True, "planned"), (False, "observed"), (False, "observed")]:
        state.__opts__["test"] = test
        ret = state.settings("label", {STATIC: 0})
        assert ret["activation"] == {"phase": phase, "pending_restart": [STATIC]}
    assert not ret["changes"] and write.call_count == 1


def test_activation_only_field(catalog):
    rows, _, _ = catalog
    rows[FLAG].update(value_in_use=1)
    state.__opts__["test"] = True
    assert state.settings("label", {FLAG: 0})["changed_fields"] == {FLAG: "value_in_use"}
