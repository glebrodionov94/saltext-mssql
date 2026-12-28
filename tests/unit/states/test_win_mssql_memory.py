"""Offline memory reconciliation through the configuration provider contract."""
from __future__ import annotations

import pytest

import saltext.mssql.modules.win_mssql_memory_mod as api
from saltext.mssql.utils import _configuration
import saltext.mssql.states.win_mssql_memory_mod as state
from saltext.mssql.utils import _sizing

MIN = "min server memory (MB)"
MAX = "max server memory (MB)"


@pytest.fixture
def memory(monkeypatch):
    values = {MIN: 1024, MAX: 8192, "show advanced options": 1}
    writes = []
    pending = {}

    def info(name, instance):
        assert instance == "LAB"
        value = values[name]
        active = 16 if name == MIN and not value else value
        if name == MAX and not value:
            active = 2147483647
        row = {
            "name": name, "value": value, "value_in_use": active,
            "minimum": 128 if name == MAX else 0, "maximum": 2147483647 if name == MAX else 32768,
            "is_dynamic": True, "is_advanced": name in (MIN, MAX),
        }
        return {"result": True, "exists": True, "item": _configuration.item(row, instance), "pending_options": pending.get(name, {})}

    def set_option(name, value, *, instance_name, confirm):
        writes.append((name, value))
        assert instance_name == "LAB" and confirm is True
        if pending.get(name):
            return {"result": False, "error": "blocked"}
        old = values[name]
        values[name] = value
        assert values[MIN] <= (values[MAX] or 2147483647)
        return {"status": "applied", "result": True, "changes": {"value": {"old": old, "new": value}}}

    monkeypatch.setattr(state, "__salt__", {"win_mssql_memory.manage": api.manage}, raising=False)
    monkeypatch.setattr(api, "__salt__", {
        "win_mssql_configuration.option_info": info,
        "win_mssql_configuration.set_option": set_option,
    }, raising=False)
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    return values, writes, pending


def test_increase_max_before_min(memory):
    _, writes, _ = memory
    assert state.managed('LAB', {"min_memory_mb": 16384, "max_memory_mb": 32768}, 'LAB')["result"] is True
    assert writes == [(MAX, 32768), (MIN, 16384)]


def test_decrease_min_before_max(memory):
    values, writes, _ = memory
    values[MIN] = 4096
    assert state.managed('LAB', {"min_memory_mb": 1024, "max_memory_mb": 2048}, 'LAB')["result"] is True
    assert writes == [(MIN, 1024), (MAX, 2048)]


def test_rejects_minimum_above_maximum(memory):
    _, writes, _ = memory
    for low, high in [(9000, 8000), (None, 512), (9000, None)]:
        result = state.managed('LAB', {k: v for k, v in {"min_memory_mb": low, "max_memory_mb": high}.items() if v is not None}, 'LAB')
        assert result["result"] is False
        assert "cannot exceed" in result["comment"]
    assert not writes


@pytest.mark.parametrize("high", [2147483648, 0, True, 4096.5])
def test_invalid_second_bound_blocks_first(memory, high):
    _, writes, _ = memory
    for test in (True, False):
        state.__opts__["test"] = test
        result = state.managed('LAB', {"min_memory_mb": 0, "max_memory_mb": high}, 'LAB')
        assert result["result"] is False and not result["changes"]
        assert not writes


def test_pending_on_second_option_blocks_first(memory):
    _, writes, pending = memory
    pending[MAX] = {"another option": (0, 1)}
    assert state.managed('LAB', {"min_memory_mb": 0, "max_memory_mb": 4096}, 'LAB')["result"] is False
    assert not writes


def test_sls_preview_apply_repeat_and_drift(memory):
    values, writes, _ = memory
    args = {"name": "memory budget", "instance_name": "LAB", "settings": {"min_memory_mb": 0}}
    state.__opts__["test"] = True
    preview = state.managed(**args)
    assert preview["name"] == "memory budget" and preview["result"] is None
    assert preview["changes"] == {"min_memory_mb": {"old": 1024, "new": 0}}
    assert not writes
    state.__opts__["test"] = False
    applied = state.managed(**args)
    assert applied["result"] is True and applied["changes"] == preview["changes"]
    values[MAX] = 4096
    repeat = state.managed(**args)
    assert repeat["result"] is True and not repeat["changes"]
    assert writes == [(MIN, 0)]
    values[MIN] = 512
    assert state.managed(**args)["result"] is True
    assert writes == [(MIN, 0), (MIN, 0)]
    assert values[MAX] == 4096


def test_second_write_failure_keeps_first_change(memory, monkeypatch):
    _, writes, pending = memory
    setter = api.__salt__["win_mssql_configuration.set_option"]

    def change_after_first(*args, **kwargs):
        result = setter(*args, **kwargs)
        pending[MAX] = {"another option": (0, 1)}
        return result

    monkeypatch.setitem(api.__salt__, "win_mssql_configuration.set_option", change_after_first)
    result = state.managed('LAB', {"min_memory_mb": 0, "max_memory_mb": 4096}, 'LAB')
    assert result["result"] is False and writes == [(MIN, 0), (MAX, 4096)]
    assert result["changes"] == {"min_memory_mb": {"old": 1024, "new": 0}}


def test_omitted_unlimited_max_and_explicit_max_only(memory):
    values, writes, _ = memory
    values[MAX] = 0
    noop = state.managed("label", {"min_memory_mb": 1024}, "LAB")
    assert noop["result"] is True and noop["changes"] == {}
    result = state.managed('LAB', {"min_memory_mb": 2048}, 'LAB')
    assert result["result"] is True and result["name"] == "LAB"
    assert state.managed('LAB', {"max_memory_mb": '4096'}, 'LAB')["result"] is True
    assert writes == [(MIN, 2048), (MAX, 4096)]


@pytest.mark.parametrize("default_max", [0, 2147483647])
def test_absent_preview_apply_repeat_and_effective_defaults(memory, default_max):
    values, writes, _ = memory
    state.__opts__["test"] = True
    preview = state.absent("reset", "LAB")
    assert preview["result"] is None and preview["name"] == "reset" and not writes
    assert preview["changes"] == {
        "min_memory_mb": {"old": 1024, "new": 0}, "max_memory_mb": {"old": 8192, "new": 2147483647}
    }
    state.__opts__["test"] = False
    applied = state.absent("reset", "LAB")
    assert applied["result"] is True and applied["changes"] == preview["changes"]
    values[MAX] = default_max
    repeat = state.absent("reset", "LAB")
    assert repeat["result"] is True and not repeat["changes"]
    assert writes == [(MIN, 0), (MAX, 2147483647)]


@pytest.mark.parametrize("flag", [0, None, "False"])
def test_invalid_test_flag_blocks_apply(memory, flag):
    state.__opts__["test"] = flag
    assert state.managed('LAB', {"min_memory_mb": 0}, 'LAB')["result"] is False
    assert not memory[1]


def test_readback_blocks_second_write(memory, monkeypatch):
    values, writes, _ = memory
    setter = api.__salt__["win_mssql_configuration.set_option"]

    def drift(*args, **kwargs):
        result = setter(*args, **kwargs)
        values[MIN] = 1024
        return result

    monkeypatch.setitem(api.__salt__, "win_mssql_configuration.set_option", drift)
    assert state.managed('LAB', {"min_memory_mb": 0, "max_memory_mb": 4096}, 'LAB')["result"] is False
    assert writes == [(MIN, 0)]


@pytest.fixture
def sizing(memory, monkeypatch):
    calls = []
    host = {
        "major_version": 16, "edition": "Developer Edition", "is_clustered": 0,
        "physical_memory_mb": 16384, "max_workers_count": 512, "stack_size_in_bytes": 2097152,
        "cpu_count": 4, "scheduler_count": 4, "online_node_count": 1, "affinity_type_desc": "AUTO",
    }
    nodes = [{"node_id": 0, "schedulers": 4, "online_scheduler_count": 4}]

    def plan(instance_name, **kwargs):
        calls.append((instance_name, kwargs))
        info = api.__salt__["win_mssql_configuration.option_info"]
        options = [dict(info(key, instance_name)["item"]["state"], name=key) for key in (MIN, MAX)]
        options.append({
            "name": "max degree of parallelism", "minimum": 0, "maximum": 64,
            "value": 0, "value_in_use": 0,
        })
        data = _sizing.plan(host, nodes, options, _sizing.Policy(**kwargs))
        return {"result": True, "instance_name": "lab", **data}

    monkeypatch.setitem(api.__salt__, "win_mssql_sizing.plan", plan)
    return calls


@pytest.mark.parametrize("args, expected", [
    ({"dynamic_alloc": True}, [(MAX, 11520)]),
    ({"min_memory_percent": 25}, [(MIN, 4096)]),
    ({"max_memory_percent": 50, "min_memory_mb": "512"}, [(MIN, 512)]),
    ({"min_memory_percent": 0, "max_memory_mb": 4096}, [(MIN, 0), (MAX, 4096)]),
    ({"min_memory_percent": 25, "dynamic_alloc": True}, [(MIN, 4096), (MAX, 11520)]),
])
def test_calculated_preview_apply_repeat(memory, sizing, args, expected):
    _, writes, _ = memory
    state.__opts__["test"] = True
    preview = state.managed('budget', args, 'LAB')
    assert preview["result"] is None and preview["name"] == "budget" and not writes
    state.__opts__["test"] = False
    applied = state.managed('LAB', args, 'LAB')
    assert applied["result"] is True and applied["changes"] == preview["changes"]
    repeat = state.managed('LAB', args, 'LAB')
    assert repeat["result"] is True and not repeat["changes"]
    assert writes == expected and len(sizing) == 3


@pytest.mark.parametrize("args", [
    {"dynamic_alloc": 1}, {"dynamic_alloc": True, "max_memory_mb": 4096},
    {"dynamic_alloc": True, "max_memory_percent": 50},
    {"min_memory_mb": 0, "min_memory_percent": 0},
    {"max_memory_mb": 4096, "max_memory_percent": 50},
    {"max_memory_percent": True}, {"min_memory_percent": -1},
    {"max_memory_percent": 0}, {"max_memory_percent": 100},
])
def test_reject_policy_before_sizing(memory, sizing, args):
    assert state.managed('LAB', args, 'LAB')["result"] is False
    assert not sizing and not memory[1]


@pytest.mark.parametrize("patch", [
    {"result": False, "reason": "unsupported"}, {"result": 1}, {"instance_name": "OTHER"},
    {"recommended": {}}, {"recommended": {"max_memory_mb": True}}, {"current": {}},
    {"recommended": {"min_memory_mb": 1024, "max_memory_mb": 16384}},
    {"warnings": ["unsafe"]}, {"sources": {}}, {"evidence": {}},
])
def test_reject_untrusted_sizing(memory, sizing, patch, monkeypatch):
    key = "win_mssql_sizing.plan"
    plan = api.__salt__[key]
    monkeypatch.setitem(api.__salt__, key, lambda **kw: {**plan(**kw), **patch})
    for test in (False, True):
        state.__opts__["test"] = test
        result = state.managed('LAB', {"dynamic_alloc": True}, 'LAB')
        assert result["result"] is False and not result["changes"] and not memory[1]


@pytest.mark.parametrize("missing", ["pending_options", "is_advanced"])
def test_incomplete_option_blocks_first_write(memory, monkeypatch, missing):
    key = "win_mssql_configuration.option_info"
    info = api.__salt__[key]

    def incomplete(name, instance):
        data = info(name, instance)
        if name == MAX:
            (data if missing == "pending_options" else data["item"]["state"]).pop(missing)
        return data

    monkeypatch.setitem(api.__salt__, key, incomplete)
    assert state.managed('LAB', {"min_memory_mb": 0}, 'LAB')["result"] is False
    assert not memory[1]


def test_sizing_warning_and_preserved_upper_bound_block_changes(memory, sizing):
    for args in ({"max_memory_percent": 90}, {"min_memory_percent": 60}):
        result = state.managed('LAB', args, 'LAB')
        assert result["result"] is False and not memory[1]


def test_inconsistent_calculated_target(memory, sizing, monkeypatch):
    key = "win_mssql_sizing.plan"
    plan = api.__salt__[key]

    def inconsistent(**kwargs):
        data = plan(**kwargs)
        data["recommended"]["max_memory_mb"] = 15000
        return data

    monkeypatch.setitem(api.__salt__, key, inconsistent)
    assert state.managed('LAB', {"dynamic_alloc": True}, 'LAB')["result"] is False
    assert not memory[1]


@pytest.mark.parametrize("step", [1, 2])
def test_verified_cleanup_failure(memory, step):
    values, writes, _ = memory
    key = "win_mssql_configuration.set_option"
    setter = api.__salt__[key]

    def fail(name, value, **kwargs):
        receipt = setter(name, value, **kwargs)
        if len(writes) == step:
            receipt.update(status="partial", result=False, name=name, value=value, value_in_use=value, is_dynamic=True,
                           error="SECRET", cleanup_error="SECRET", manual_intervention_required=True)
        return receipt

    api.__salt__[key] = fail
    result = state.managed('LAB', {"min_memory_mb": 512, "max_memory_mb": 4096}, 'LAB')
    assert result["result"] is False and "SECRET" not in str(result)
    assert "manual intervention" in result["comment"]
    assert result["manual_intervention_required"] is True
    assert list(result["changes"]) == ["min_memory_mb", "max_memory_mb"][:step] and len(writes) == step


def test_forged_consistent_recommendation(memory, sizing):
    key = "win_mssql_sizing.plan"
    planner = api.__salt__[key]

    def forge(**kwargs):
        plan = planner(**kwargs)
        plan["recommended"]["max_memory_mb"] = 4096
        plan["changes"]["max_memory_mb"]["new"] = 4096
        return plan

    api.__salt__[key] = forge
    assert state.managed('LAB', {"max_memory_percent": 60}, 'LAB')["result"] is False
    assert not memory[1]


def test_unlimited_positive_catalog_minimum(memory, sizing):
    memory[0][MAX] = 0
    assert state.managed('LAB', {"max_memory_mb": 2147483647}, 'LAB')["changes"] == {}
    assert state.managed('LAB', {"dynamic_alloc": True}, 'LAB')["result"] is True
    assert memory[1] == [(MAX, 11520)]


def test_final_pair_drift(memory):
    key = "win_mssql_configuration.set_option"
    setter = api.__salt__[key]

    def drift(name, value, **kwargs):
        receipt = setter(name, value, **kwargs)
        if name == MAX:
            memory[0][MIN] = 2048
        return receipt

    api.__salt__[key] = drift
    assert state.managed('LAB', {"min_memory_mb": 512, "max_memory_mb": 4096}, 'LAB')["result"] is False
    assert len(memory[1]) == 2

@pytest.mark.parametrize("bad", [None, {}, [], {"unknown": 1}, {"dynamic_alloc": None}])
def test_invalid_settings_before_read(monkeypatch, bad):
    monkeypatch.setattr(api, "__salt__", {"win_mssql_configuration.option_info": lambda *_: pytest.fail("read")}, raising=False)
    result = api.manage(bad, test=True)
    assert result["status"] == "failed" and result["changes"] == {}



def test_read_settings_no_change(memory, monkeypatch):
    from unittest.mock import Mock

    row = dict.fromkeys(api._SIZES + api._FLAGS, 0)
    row.update(min_server_memory_configured_mb=1024, min_server_memory_active_mb=1024,
               max_server_memory_configured_mb=8192, max_server_memory_active_mb=8192)
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    monkeypatch.setattr(api, "connect", Mock())
    monkeypatch.setattr(api, "execute_query", Mock(return_value={"rows": [row]}))
    item = api.info("LAB")["item"]
    assert api.manage(item["settings"], **item["scope"], test=True)["status"] == "noop"
    assert not memory[1]
