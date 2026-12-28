"""Offline startup parameter contracts; no SQL, WMI or real file probes."""

import os
import stat
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_instance_mod as api
from saltext.mssql.utils import _startup

RAW = r'-d"C:\SQL Data\master.mdf";-x;-t123;-eC:\SQL\ERRORLOG;-lC:\SQL\mastlog.ldf;-T3226;'


@pytest.fixture
def local(monkeypatch):
    instance = dict(name="ERP", instance_id="MSSQL16.ERP", service_name="MSSQL$ERP")
    caps = dict(major=16, engine=3, clustered=0, instance_name="ERP", service="ERP",
                host=os.environ.get("COMPUTERNAME", "HOST"), master_data=r"C:\SQL Data\master.mdf",
                master_log=r"C:\SQL\mastlog.ldf", error_log=r"C:\SQL\ERRORLOG")
    monkeypatch.setenv("COMPUTERNAME", caps["host"])
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    monkeypatch.setattr(api, "discover_instances", lambda: [instance])
    monkeypatch.setattr(api, "connect", Mock())
    monkeypatch.setattr(api, "execute_query", Mock(return_value={"rows": [caps]}))
    data = SimpleNamespace(raw=RAW, writes=[], instance=instance, caps=caps)

    def wmi(service, old=None, new=None):
        assert service == "MSSQL$ERP"
        if new is not None:
            data.writes.append(new)
            assert data.raw == old
            data.raw = new
        return data.raw

    monkeypatch.setattr(_startup, "parameters", wmi)
    return data


def test_read(local, monkeypatch):
    read = api.startup_parameters
    from saltext.mssql.utils import _startup_parameters as startup

    monkeypatch.setattr(startup, "_check_file", Mock())
    result = read("ERP")
    assert result == {"result": True, "exists": True, "item": {
        "id": {}, "scope": {"instance_name": "ERP"},
        "settings": {"trace_flags": [3226], "internal_trace_flags": [123]},
        "state": {key: local.caps[key] for key in ("master_data", "master_log", "error_log")},
    }}
    assert api.manage_startup_parameters("ERP", result["item"]["settings"], test=True)["status"] == "noop"
    assert not local.writes


@pytest.fixture
def checked(local, monkeypatch):
    from saltext.mssql.utils import _startup_parameters as startup

    monkeypatch.setattr(startup, "_check_file", Mock())
    return local


def test_state_lifecycle(checked, monkeypatch):
    manage = api.manage_startup_parameters
    from saltext.mssql.states import win_mssql_instance_mod as state

    opts = {"test": True}
    functions = {"win_mssql_instance.manage_startup_parameters": manage}
    monkeypatch.setattr(state, "__salt__", functions, raising=False)
    monkeypatch.setattr(state, "__opts__", opts, raising=False)
    assert state.__virtual__() == "win_mssql_instance"
    args = dict(name="startup label", instance_name="ERP", settings={"trace_flags": [3226, 1118]})
    preview = state.startup_parameters(**args)
    assert preview["result"] is None and not checked.writes
    assert preview["changes"] == {"trace_flags": {"old": [3226], "new": [1118, 3226]}}
    opts["test"] = False
    applied = state.startup_parameters(**args)
    assert applied["result"] is True and applied["restart_required"]
    assert applied["name"] == args["name"] and applied["changes"] == preview["changes"]
    repeat = state.startup_parameters(**args)
    assert repeat["result"] is True and not repeat["changes"]
    assert checked.writes == [RAW + "-T1118;"]
    checked.raw = RAW
    assert state.startup_parameters(**args)["changes"] == preview["changes"]
    assert len(checked.writes) == 2


def test_explicit_internal_only(checked):
    manage = api.manage_startup_parameters
    assert manage("ERP", dict(internal_trace_flags=[]), confirm=True)["result"] is False
    assert not checked.writes
    result = manage("ERP", dict(internal_trace_flags=[]), allow_remove=True, confirm=True)
    assert result["result"] is True
    assert checked.writes == [RAW.replace("-t123;", "")]
    result = manage("ERP", dict(trace_flags=[], internal_trace_flags=[123]), allow_remove=True, confirm=True)
    assert result["result"] is True
    assert checked.raw == RAW.replace("-t123;", "").replace("-T3226;", "-t123;")


@pytest.mark.parametrize("kwargs", [
    {}, {"trace_flags": [True]}, {"trace_flags": [0]}, {"internal_trace_flags": [2147483648]},
    {"trace_flags": [1, 1]}, {"trace_flags": ["-f"]}, {"internal_trace_flags": "-m"},
    {"trace_flags": [1], "allow_remove": 1}, {"trace_flags": [], "allow_remove": "yes"},
])
def test_rejected_fields(checked, kwargs):
    assert api.manage_startup_parameters("ERP", settings={k: v for k, v in kwargs.items() if k != "allow_remove"},
                                         allow_remove=kwargs.get("allow_remove", False), confirm=True)["result"] is False
    assert not checked.writes


def test_no_confirmation_or_mismatched_readback(checked, monkeypatch):
    manage = api.manage_startup_parameters
    assert manage("ERP", {"trace_flags": [3226, 1]})["result"] is False
    assert not checked.writes
    wmi = Mock(return_value=RAW)
    monkeypatch.setattr(_startup, "parameters", wmi)
    assert manage("ERP", dict(trace_flags=[3226, 1]), confirm=True)["result"] is False
    assert sum(len(call.args) == 3 for call in wmi.call_args_list) == 1


def refused(data):
    assert api.startup_parameters("ERP")["result"] is False
    assert api.manage_startup_parameters("ERP", dict(trace_flags=[1, 3226]), confirm=True)["result"] is False
    assert not data.writes


@pytest.mark.parametrize("bad", [
    "", RAW + "-T3226", RAW + "-t123", RAW + "-T0", RAW + "-tX", RAW + "-t01",
    RAW + "-T2147483648", RAW + "-x -m", RAW + ';', RAW + '-x"', RAW + '/T11',
    RAW.replace("-e", "-E"), RAW.split(";", 1)[1], RAW + r"-eC:\SQL\ERRORLOG",
    RAW.replace("master.mdf", "other.mdf"), RAW.replace("-x", "-x\n-T1"),
])
def test_ambiguous_layout(checked, bad):
    checked.raw = bad
    refused(checked)


@pytest.mark.parametrize("field,bad", [
    ("master_data", r"C:\SQL\wrong.ldf"), ("master_log", r"C:\SQL\wrong.mdf"),
    ("error_log", r"C:\SQL\db.mdf"), ("error_log", r"C:\SQL\mastlog.ldf"),
    ("error_log", r"\\server\log"), ("error_log", r"C:\..\log"), ("error_log", "log"),
    ("error_log", r"C:\SQL\AUX.txt"), ("error_log", r"C:\SQL\log:ads"),
    ("error_log", r"C:\SQL\%x%"), ("error_log", r"C:\SQL.\log"),
])
def test_invalid_file_even_when_active(checked, field, bad):
    checked.raw = RAW.replace(checked.caps[field], bad)
    checked.caps[field] = bad
    refused(checked)


@pytest.mark.parametrize("field", ["service_name", "instance_id", "host", "service", "instance_name"])
def test_wrong_service(checked, field):
    (checked.instance if field in checked.instance else checked.caps)[field] = "OTHER"
    refused(checked)


def test_changed_at_write_boundary(checked, monkeypatch):
    wmi = Mock(side_effect=[RAW, RAW + "-x"])
    monkeypatch.setattr(_startup, "parameters", wmi)
    assert not api.manage_startup_parameters("ERP", dict(trace_flags=[1, 3226]), confirm=True)["result"]
    assert all(len(call.args) == 1 for call in wmi.call_args_list)


@pytest.mark.parametrize("defect", ["missing", "empty", "directory", "link", "remote", "junction", None])
def test_storage_checks(local, monkeypatch, defect):
    from saltext.mssql.utils import _startup_parameters as startup

    kernel = Mock()
    kernel.GetDriveTypeW.return_value = 4 if defect == "remote" else 3
    monkeypatch.setattr(startup, "ctypes", SimpleNamespace(windll=SimpleNamespace(kernel32=kernel)))
    target = Mock()
    parent = Mock()
    parent.lstat.return_value = SimpleNamespace(st_mode=stat.S_IFDIR,
                                               st_file_attributes=1024 if defect == "junction" else 0)
    target.parents = [parent]
    target.lstat.return_value = SimpleNamespace(
        st_mode=stat.S_IFDIR if defect == "directory" else stat.S_IFREG,
        st_file_attributes=0, st_nlink=2 if defect == "link" else 1,
        st_size=0 if defect == "empty" else 1,
    )
    if defect == "missing":
        target.lstat.side_effect = FileNotFoundError
    monkeypatch.setattr(startup, "Path", Mock(return_value=target))
    if defect:
        refused(local)
    else:
        assert api.startup_parameters("ERP")["result"] is True
