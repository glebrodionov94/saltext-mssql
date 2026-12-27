"""Offline memory reconciliation through the configuration provider contract."""
from __future__ import annotations

import pytest

import saltext.mssql.states.win_mssql_memory_mod as state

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
            "minimum": 128 if name == MAX else 0, "maximum": 32768,
            "is_dynamic": True, "is_advanced": name in (MIN, MAX),
        }
        return {"result": True, "exists": True, "option": row, "pending_options": pending.get(name, {})}

    def set_option(name, value, *, instance_name, confirm):
        writes.append((name, value))
        assert instance_name == "LAB" and confirm is True
        if pending.get(name):
            return {"result": False, "error": "blocked"}
        old = values[name]
        values[name] = value
        assert values[MIN] <= (values[MAX] or 2147483647)
        return {"result": True, "changes": {"value": {"old": old, "new": value}}}

    monkeypatch.setattr(state, "__salt__", {
        "win_mssql_configuration.option_info": info,
        "win_mssql_configuration.set_option": set_option,
    }, raising=False)
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    return values, writes, pending


def test_increase_max_before_min(memory):
    _, writes, _ = memory
    assert state.managed(16384, 32768, "LAB")["result"] is True
    assert writes == [(MAX, 32768), (MIN, 16384)]


def test_decrease_min_before_max(memory):
    values, writes, _ = memory
    values[MIN] = 4096
    assert state.managed(1024, 2048, "LAB")["result"] is True
    assert writes == [(MIN, 1024), (MAX, 2048)]


def test_rejects_minimum_above_maximum(memory):
    _, writes, _ = memory
    for low, high in [(9000, 8000), (None, 512), (9000, None)]:
        result = state.managed(low, high, "LAB")
        assert result["result"] is False
        assert "cannot exceed" in result["comment"]
    assert not writes


@pytest.mark.parametrize("high", [65536, 0, True, 4096.5])
def test_invalid_second_bound_blocks_first(memory, high):
    _, writes, _ = memory
    for test in (True, False):
        state.__opts__["test"] = test
        result = state.managed(0, high, "LAB")
        assert result["result"] is False and not result["changes"]
        assert not writes


def test_pending_on_second_option_blocks_first(memory):
    _, writes, pending = memory
    pending[MAX] = {"another option": (0, 1)}
    assert state.managed(0, 4096, "LAB")["result"] is False
    assert not writes


def test_sls_preview_apply_repeat_and_drift(memory):
    values, writes, _ = memory
    args = {"name": "memory budget", "instance_name": "LAB", "min_memory_mb": 0}
    state.__opts__["test"] = True
    preview = state.managed(**args)
    assert preview["name"] == "memory budget" and preview["result"] is None
    assert preview["changes"] == {MIN: {"old": 1024, "new": 0}}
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
    setter = state.__salt__["win_mssql_configuration.set_option"]

    def change_after_first(*args, **kwargs):
        result = setter(*args, **kwargs)
        pending[MAX] = {"another option": (0, 1)}
        return result

    monkeypatch.setitem(state.__salt__, "win_mssql_configuration.set_option", change_after_first)
    result = state.managed(0, 4096, "LAB")
    assert result["result"] is False and writes == [(MIN, 0), (MAX, 4096)]
    assert result["changes"] == {MIN: {"old": 1024, "new": 0}}


def test_omitted_unlimited_max_and_explicit_max_only(memory):
    values, writes, _ = memory
    values[MAX] = 0
    noop = state.managed(instance_name="LAB")
    assert noop["result"] is True and noop["changes"] == {}
    result = state.managed(min_memory_mb=2048, instance_name="LAB")
    assert result["result"] is True and result["name"] == "LAB"
    assert state.managed(max_memory_mb="4096", instance_name="LAB")["result"] is True
    assert writes == [(MIN, 2048), (MAX, 4096)]
