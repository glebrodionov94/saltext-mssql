"""Offline MAXDOP state checks against the configuration provider contract."""

import pytest

import saltext.mssql.modules.win_mssql_maxdop_mod as api
from saltext.mssql.utils import _configuration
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
        option = row.copy() if name == _OPTION else dict(row, name=name, value=1, value_in_use=1, is_advanced=False)
        return {"result": True, "exists": True, "item": _configuration.item(option, instance), "pending_options": pending}

    def write(name, value, instance_name, confirm):
        writes.append((name, value, instance_name, confirm))
        changes = {"value": {"old": row["value"], "new": value}}
        row.update(value=value, value_in_use=value)
        return {"status": "applied", "result": True, "changes": changes, **row}

    monkeypatch.setattr(state, "__salt__", {"win_mssql_maxdop.manage": api.manage}, raising=False)
    monkeypatch.setattr(api, "__salt__", {
        "win_mssql_configuration.option_info": read,
        "win_mssql_configuration.set_option": write,
    }, raising=False)
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    return row, pending, writes


@pytest.mark.parametrize("value", [True, 4.5, "1_0", -1, 1025])
def test_invalid_value_never_plans_or_writes(server, value):
    for preview in (True, False):
        state.__opts__["test"] = preview
        ret = state.managed('REPORTS', {"value": value}, 'REPORTS')
        assert ret["result"] is False and ret["changes"] == {}
    assert not server[2]


def test_pending_configuration_blocks_preview_and_apply(server):
    row, pending, writes = server
    pending["remote access"] = (0, 1)
    for preview in (True, False):
        state.__opts__["test"] = preview
        assert state.managed('REPORTS', {"value": 1}, 'REPORTS')["result"] is False
    pending.clear()
    row["value_in_use"] = 1
    assert state.managed('REPORTS', {"value": 4}, 'REPORTS')["result"] is False
    assert not writes


def test_label_preview_apply_repeat_and_drift(server):
    row, _, writes = server
    expected = {"value": {"old": 4, "new": 0}}
    state.__opts__["test"] = True
    preview = state.managed('reset', {"value": '0'}, 'REPORTS')
    assert preview["name"] == "reset" and preview["result"] is None
    assert preview["changes"] == expected and not writes
    state.__opts__["test"] = False
    applied = state.managed('reset', {"value": '0'}, 'REPORTS')
    assert applied["result"] is True and applied["changes"] == expected
    for preview_mode in (True, False):
        state.__opts__["test"] = preview_mode
        repeat = state.managed('REPORTS', {"value": 0}, 'REPORTS')
        assert repeat["result"] is True and repeat["changes"] == {}
        assert repeat["name"] == "REPORTS"
    assert writes == [(_OPTION, 0, "REPORTS", True)]
    row.update(value=4, value_in_use=4)
    assert state.managed('REPORTS', {"value": 0}, 'REPORTS')["changes"] == expected
    assert len(writes) == 2


@pytest.mark.parametrize("field", ["value", "value_in_use"])
def test_success_requires_verified_readback(server, field):
    row, _, writes = server
    key = "win_mssql_configuration.set_option"
    write = api.__salt__[key]

    def stale(*args, **kwargs):
        result = write(*args, **kwargs)
        row[field] = 4
        return result

    api.__salt__[key] = stale
    ret = state.managed('REPORTS', {"value": 1}, 'REPORTS')
    assert ret["result"] is False and ret["changes"] == {}
    assert len(writes) == 1


def test_provider_noop_does_not_report_planned_changes(server):
    def concurrent(*args, **kwargs):
        server[0].update(value=1, value_in_use=1)
        return {"status": "noop", "result": True, "changes": {}, **server[0]}

    api.__salt__["win_mssql_configuration.set_option"] = concurrent
    ret = state.managed('REPORTS', {"value": 1}, 'REPORTS')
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

    api.__salt__["win_mssql_configuration.set_option"] = fail
    ret = state.managed('REPORTS', {"value": 1}, 'REPORTS')
    assert ret["result"] is False and len(writes) == 1
    assert "provider secret" not in ret["comment"]
    if not raises:
        assert "show advanced options" in ret["comment"]


@pytest.mark.parametrize("mode,target", [("dynamic", 8), ("absent", 0)])
def test_preview_apply_repeat_and_drift(server, mode, target):
    row, _, writes = server
    calls = []

    def plan(instance_name):
        calls.append(instance_name)
        return _automatic_plan(row)

    api.__salt__["win_mssql_sizing.plan"] = plan

    def reconcile():
        if mode == "absent":
            return state.absent("parallelism", "REPORTS")
        return state.managed('parallelism', {"dynamic_alloc": True}, 'REPORTS')

    expected = {"value": {"old": 4, "new": target}}
    state.__opts__["test"] = True
    preview = reconcile()
    assert preview["result"] is None and preview["name"] == "parallelism"
    assert preview["changes"] == expected and not writes
    state.__opts__["test"] = False
    applied = reconcile()
    assert applied["result"] is True and applied["changes"] == expected
    for preview_mode in (True, False):
        state.__opts__["test"] = preview_mode
        repeat = reconcile()
        assert repeat["result"] is True and repeat["changes"] == {}
    assert writes == [(_OPTION, target, "REPORTS", True)]
    row.update(value=4, value_in_use=4)
    assert reconcile()["changes"] == expected
    assert len(writes) == 2
    assert calls == (["REPORTS"] * 5 if mode == "dynamic" else [])


def _automatic_plan(row):
    from saltext.mssql.utils import _sizing

    host = {
        "major_version": 15, "edition": "Standard Edition", "is_clustered": 0,
        "physical_memory_mb": 8192, "max_workers_count": 640, "stack_size_in_bytes": 2097152,
        "cpu_count": 12, "scheduler_count": 12, "affinity_type_desc": "AUTO",
        "online_node_count": 1,
    }
    nodes = [{"node_id": 0, "schedulers": 12, "online_scheduler_count": 12}]
    options = [row]
    for bound, value in (("min", 0), ("max", 4096)):
        options.append({"name": f"{bound} server memory (MB)", "value": value,
                        "value_in_use": value, "minimum": 0, "maximum": 2147483647})
    return {"result": True, "instance_name": "Reports", **_sizing.plan(host, nodes, options)}


@pytest.mark.parametrize("kwargs", [
    {}, {"value": 0, "dynamic_alloc": True}, {"value": 2, "dynamic_alloc": False},
    {"dynamic_alloc": 1}, {"value": 2, "dynamic_alloc": "false"},
])
def test_only_explicit_dynamic_mode_calls_sizing(server, kwargs):
    calls = []
    api.__salt__["win_mssql_sizing.plan"] = lambda **kw: calls.append(kw)
    ret = state.managed('REPORTS', kwargs, 'REPORTS')
    assert not calls
    if kwargs.get("dynamic_alloc") is False:
        assert ret["result"] is True
    else:
        assert ret["result"] is False and not server[2]


@pytest.mark.parametrize("flag", [None, 0, 1, "false", "true"])
def test_ambiguous_test_rejected_before_provider_access(server, flag):
    calls = []
    state.__opts__["test"] = flag
    api.__salt__["win_mssql_sizing.plan"] = lambda **kw: calls.append(kw)
    assert state.managed('REPORTS', {"value": 1}, 'REPORTS')["result"] is False
    assert state.absent("reset", "REPORTS")["result"] is False
    assert state.managed('REPORTS', {"dynamic_alloc": True}, 'REPORTS')["result"] is False
    assert not calls and not server[2]


@pytest.mark.parametrize("key,bad", [
    ("result", False), ("result", 1), ("instance_name", "OTHER"), ("reason", "unsupported"),
    ("warnings", ["unsafe"]), ("sources", {"maxdop": "explicit"}), ("current", {}),
    ("evidence", {}), ("evidence.is_clustered", 1), ("evidence.online_schedulers", 2),
    ("recommended", {}), ("recommended.maxdop", 0), ("recommended.maxdop", True),
    ("recommended.maxdop", "8"), ("recommended.maxdop", 8.0), ("recommended.maxdop", 9),
    ("changes", {}), ("stale", None), ("raises", None),
])
def test_reject_unsafe_sizing_before_write(server, key, bad):
    row, _, writes = server
    plan = _automatic_plan(row)
    if key == "stale":
        row.update(value=2, value_in_use=2)
    elif "." in key:
        section, field = key.split(".")
        plan[section][field] = bad
    else:
        plan[key] = bad

    def sizing(instance_name):
        if key == "raises":
            raise ValueError("provider secret")
        return plan

    api.__salt__["win_mssql_sizing.plan"] = sizing
    for preview in (True, False):
        state.__opts__["test"] = preview
        ret = state.managed('REPORTS', {"dynamic_alloc": True}, 'REPORTS')
        assert ret["result"] is False and ret["changes"] == {}
        assert "provider secret" not in ret["comment"]
    assert not writes


@pytest.mark.parametrize("valid", [True, False])
def test_cleanup_failure(server, valid):
    key = "win_mssql_configuration.set_option"
    setter = api.__salt__[key]

    def fail(*args, **kwargs):
        result = setter(*args, **kwargs)
        result.update(status="partial", result=False, cleanup_error="SECRET", manual_intervention_required=True)
        if not valid:
            result["value_in_use"] = 4
        return result

    api.__salt__[key] = fail
    result = state.absent("reset", "REPORTS")
    assert result["result"] is False and "SECRET" not in str(result)
    assert bool(result["changes"]) is valid and len(server[2]) == 1
    assert result["manual_intervention_required"] is True


@pytest.mark.parametrize("major,accepted", [(14, False), (15, True)])
def test_automatic_version_gate(server, major, accepted):
    plan = _automatic_plan(server[0])
    plan["evidence"]["major_version"] = major
    api.__salt__["win_mssql_sizing.plan"] = lambda **kwargs: plan
    assert state.managed('REPORTS', {"dynamic_alloc": True}, 'REPORTS')["result"] is accepted
    assert bool(server[2]) is accepted

@pytest.mark.parametrize("bad", [None, {}, [], {"unknown": 1}, {"dynamic_alloc": None}])
def test_invalid_settings_before_read(monkeypatch, bad):
    monkeypatch.setattr(api, "__salt__", {"win_mssql_configuration.option_info": lambda *_: pytest.fail("read")}, raising=False)
    result = api.manage(bad, test=True)
    assert result["status"] == "failed" and result["changes"] == {}



def test_read_settings_no_change(server):
    api.__salt__["win_mssql_sizing.plan"] = lambda **kwargs: _automatic_plan(server[0])
    item = api.info("REPORTS")["item"]
    assert api.manage(item["settings"], "REPORTS", test=True)["status"] == "noop"
    assert not server[2]
