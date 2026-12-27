"""Offline MAXDOP state checks against the configuration provider contract."""

import pytest

import saltext.mssql.states.win_mssql_maxdop_mod as state


_OPTION = "max degree of parallelism"


@pytest.fixture
def server(monkeypatch):
    row = {"name": _OPTION, "minimum": 0, "maximum": 1024, "value": 4,
           "value_in_use": 4, "is_dynamic": True, "is_advanced": True}
    pending = {}
    writes = []

    def read(name, instance):
        assert instance == "REPORTS"
        assert name in (_OPTION, "show advanced options")
        option = row.copy() if name == _OPTION else {"value": 1, "value_in_use": 1}
        return {"result": True, "exists": True, "option": option, "pending_options": pending}

    def write(name, value, instance_name, confirm):
        writes.append((name, value, instance_name, confirm))
        changes = {"value": {"old": row["value"], "new": value}}
        row.update(value=value, value_in_use=value)
        return {"result": True, "changes": changes, **row}

    monkeypatch.setattr(state, "__salt__", {
        "win_mssql_configuration.option_info": read,
        "win_mssql_configuration.set_option": write,
    }, raising=False)
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    return row, pending, writes


@pytest.mark.parametrize("value", [True, 4.5, "1_0", -1, 1025])
def test_invalid_value_never_plans_or_writes(server, value):
    for preview in (True, False):
        state.__opts__["test"] = preview
        ret = state.managed(value, "REPORTS")
        assert ret["result"] is False and ret["changes"] == {}
    assert not server[2]


def test_pending_configuration_blocks_preview_and_apply(server):
    row, pending, writes = server
    pending["remote access"] = (0, 1)
    for preview in (True, False):
        state.__opts__["test"] = preview
        assert state.managed(1, "REPORTS")["result"] is False
    pending.clear()
    row["value_in_use"] = 1
    assert state.managed(4, "REPORTS")["result"] is False
    assert not writes


def test_label_preview_apply_repeat_and_drift(server):
    row, _, writes = server
    expected = {"max_degree_of_parallelism": {"old": 4, "new": 0}}
    state.__opts__["test"] = True
    preview = state.managed(name="reset", value="0", instance_name="REPORTS")
    assert preview["name"] == "reset" and preview["result"] is None
    assert preview["changes"] == expected and not writes
    state.__opts__["test"] = False
    applied = state.managed("0", "REPORTS", name="reset")
    assert applied["result"] is True and applied["changes"] == expected
    for preview_mode in (True, False):
        state.__opts__["test"] = preview_mode
        repeat = state.managed(0, "REPORTS")
        assert repeat["result"] is True and repeat["changes"] == {}
        assert repeat["name"] == "REPORTS"
    assert writes == [(_OPTION, 0, "REPORTS", True)]
    row.update(value=4, value_in_use=4)
    assert state.managed(0, "REPORTS")["changes"] == expected
    assert len(writes) == 2


@pytest.mark.parametrize("field", ["value", "value_in_use"])
def test_success_requires_verified_readback(server, field):
    row, _, writes = server
    key = "win_mssql_configuration.set_option"
    write = state.__salt__[key]

    def stale(*args, **kwargs):
        result = write(*args, **kwargs)
        row[field] = 4
        return result

    state.__salt__[key] = stale
    ret = state.managed(1, "REPORTS")
    assert ret["result"] is False and ret["changes"] == {}
    assert len(writes) == 1


def test_provider_noop_does_not_report_planned_changes(server):
    def concurrent(*args, **kwargs):
        server[0].update(value=1, value_in_use=1)
        return {"result": True, "changes": {}, **server[0]}

    state.__salt__["win_mssql_configuration.set_option"] = concurrent
    ret = state.managed(1, "REPORTS")
    assert ret["result"] is True and ret["changes"] == {}


@pytest.mark.parametrize("raises", [True, False])
def test_failed_write_is_not_replayed_or_disclosed(server, raises):
    row, _, writes = server

    def fail(*args, **kwargs):
        writes.append(args)
        row.update(value=1, value_in_use=1)
        if raises:
            raise ValueError("provider secret")
        return {"result": False, "error": "provider secret", "manual_intervention_required": True}

    state.__salt__["win_mssql_configuration.set_option"] = fail
    ret = state.managed(1, "REPORTS")
    assert ret["result"] is False and len(writes) == 1
    assert "provider secret" not in ret["comment"]
    if not raises:
        assert "show advanced options" in ret["comment"]
