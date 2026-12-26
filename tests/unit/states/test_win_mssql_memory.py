"""Tests for safe SQL Server memory setting order."""
from __future__ import annotations
import saltext.mssql.states.win_mssql_memory_mod as state

def test_increase_max_before_min(monkeypatch):
    values = {"min server memory (MB)": 1024, "max server memory (MB)": 8192}
    calls = []
    def info(name, instance):
        return {"result": True, "exists": True, "option": {"value": values[name]}}
    def set_option(name, value, **kwargs):
        calls.append(name)
        values[name] = value
        return {"result": True}
    monkeypatch.setattr(state, "__salt__", {
        "win_mssql_configuration.option_info": info,
        "win_mssql_configuration.set_option": set_option,
    }, raising=False)
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    result = state.managed(min_memory_mb=16384, max_memory_mb=32768)
    assert result["result"] is True
    assert calls == ["max server memory (MB)", "min server memory (MB)"]

def test_decrease_min_before_max(monkeypatch):
    values = {"min server memory (MB)": 4096, "max server memory (MB)": 32768}
    calls = []
    def info(name, instance):
        return {"result": True, "exists": True, "option": {"value": values[name]}}
    def set_option(name, value, **kwargs):
        calls.append(name)
        values[name] = value
        return {"result": True}
    monkeypatch.setattr(state, "__salt__", {
        "win_mssql_configuration.option_info": info,
        "win_mssql_configuration.set_option": set_option,
    }, raising=False)
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    result = state.managed(min_memory_mb=1024, max_memory_mb=2048)
    assert result["result"] is True
    assert calls == ["min server memory (MB)", "max server memory (MB)"]

def test_rejects_minimum_above_maximum(monkeypatch):
    values = {"min server memory (MB)": 1024, "max server memory (MB)": 8192}
    monkeypatch.setattr(state, "__salt__", {
        "win_mssql_configuration.option_info": lambda name, instance: {
            "result": True, "exists": True, "option": {"value": values[name]}
        }
    }, raising=False)
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    result = state.managed(min_memory_mb=9000, max_memory_mb=8000)
    assert result["result"] is False
    assert "cannot exceed" in result["comment"]
