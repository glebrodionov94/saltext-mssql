"""Offline tempdb file management contracts."""

from unittest.mock import MagicMock

import pytest

from saltext.mssql.modules import win_mssql_tempdb_mod as mod


@pytest.fixture
def catalog(monkeypatch):
    monkeypatch.setenv("COMPUTERNAME", "VM")
    monkeypatch.setattr(mod, "__pillar__", {}, raising=False)
    connect = MagicMock()
    monkeypatch.setattr(mod, "connect", connect)
    cursor = connect.return_value.cursor.return_value
    cursor.nextset.return_value = None
    rows = [
        dict(file_id=1, name="tempdev", type_desc="ROWS", physical_name="D:/temp.mdf",
             configured=1024, current_pages=2048, growth=128, is_percent_growth=False,
             max_size=-1, used_pages=12),
        dict(file_id=2, name="templog", type_desc="LOG", physical_name="D:/temp.ldf",
             configured=1024, current_pages=1024, growth=10, is_percent_growth=True,
             max_size=8192, used_pages=None),
    ]
    target = dict(host="VM", instance="MSSQLSERVER")
    writes = []

    def execute(sql, params):
        if "ALTER DATABASE" in sql:
            writes.append((sql, params))
            return
        source = rows if "used_pages" in sql else [target]
        cursor.description = [(key,) for key in source[0]]
        cursor.__iter__.return_value = [tuple(row.values()) for row in source]

    cursor.execute.side_effect = execute
    return rows, target, writes, connect


def test_preview_and_autogrowth(catalog):
    _, _, writes, _ = catalog
    assert mod.manage({"files": {"tempdev": {"size_mb": 8}}}, test=True)["result"] is True
    result = mod.manage({"files": {"tempdev": {"size_mb": 32}}}, test=True)
    assert result["result"] is True and result["status"] == "planned" and not result["changes"]
    assert result["plan"]["files"] == {"tempdev": {"size_mb": {"old": 8, "new": 32}}}
    assert not writes


@pytest.mark.parametrize("flags", [{}, {"confirm": 1}, {"test": "True"}, {"test": 0, "confirm": True}])
def test_literal_confirmation(catalog, flags):
    assert mod.manage({"files": {"tempdev": {"growth_mb": 2}}}, **flags)["result"] is False
    catalog[-1].assert_not_called()


@pytest.mark.parametrize("bad", [None, {}, {"size_mb": 4}, {"size_mb": 16}, {"growth_mb": True},
                                 {"growth_mb": 0}, {"size_mb": "32"}, {"path": "x"},
                                 {"size_mb": 65}, {"size_mb": 4.5}])
def test_entire_plan_before_ddl(catalog, bad):
    files = {"tempdev": {"growth_mb": 4}, "templog": bad}
    if bad == {"size_mb": 16}:
        catalog[0][1]["current_pages"] = 2048
    assert mod.manage({"files": files}, confirm=True)["result"] is False
    assert not catalog[2]


def test_apply_repeat_and_percent_conversion(catalog):
    rows, _, writes, connect = catalog
    cursor = connect.return_value.cursor.return_value
    execute = cursor.execute.side_effect

    def apply(sql, params):
        execute(sql, params)
        if "ALTER DATABASE" in sql:
            if "SIZE = 32MB" in sql:
                rows[0].update(configured=4096, current_pages=4096)
            elif "FILEGROWTH = 4MB" in sql:
                rows[1].update(growth=512, is_percent_growth=False)

    cursor.execute.side_effect = apply
    files = {"tempdev": {"size_mb": 32}, "templog": {"growth_mb": 4}}
    result = mod.manage({"files": files}, confirm=True)
    assert result["result"] is True
    assert result["changes"]["files"]["templog"]["growth_mb"]["old"] == {"percent": 10}
    assert not mod.manage({"files": files}, confirm=True)["changes"]
    assert len(writes) == 2
    for sql, params in writes:
        assert "IsClustered" in sql and "IsHadrEnabled" in sql and "THROW" in sql
        assert "MODIFY FILE" in sql and "f.file_id = ?" in sql and params


def test_partial_failure(catalog):
    rows, _, writes, connect = catalog
    cursor = connect.return_value.cursor.return_value
    execute = cursor.execute.side_effect

    def fail(sql, params):
        execute(sql, params)
        if "ALTER DATABASE" in sql:
            if len(writes) == 2:
                raise RuntimeError("secret")
            rows[0].update(configured=4096, current_pages=4096)

    cursor.execute.side_effect = fail
    result = mod.manage({"files": {"tempdev": {"size_mb": 32, "growth_mb": 2},
                         "templog": {"growth_mb": 4}}}, confirm=True)
    assert result["result"] is False and "secret" not in str(result)
    assert result["changes"]["files"] == {"tempdev": {"size_mb": {"old": 8, "new": 32}}}
    assert len(writes) == 2


@pytest.mark.parametrize("field,value", [("host", "REMOTE"), ("instance", "OTHER"), ("host", None)])
def test_identity(catalog, field, value):
    catalog[1][field] = value
    assert mod.manage({"files": {"tempdev": {"growth_mb": 2}}}, confirm=True)["result"] is False
    assert not catalog[2]


def test_requires_matching_readback(catalog):
    rows, _, writes, _ = catalog
    rows[0]["name"] = "temp]dev"
    result = mod.manage({"files": {"temp]dev": {"growth_mb": 2}}}, confirm=True)
    assert result["result"] is False and not result["changes"]
    assert len(writes) == 1 and "[temp]]dev]" in writes[0][0]


@pytest.mark.parametrize("name", ["missing", "TEMPDEV", "", "tempdev "])
def test_only_existing(catalog, name):
    assert mod.manage({"files": {name: {"growth_mb": 2}}}, confirm=True)["result"] is False
    assert not catalog[2]


def test_state(monkeypatch, catalog):
    from saltext.mssql.states import win_mssql_tempdb_mod as state

    monkeypatch.setattr(state, "__salt__", {"win_mssql_tempdb.manage": mod.manage}, raising=False)
    opts = {"test": True}
    monkeypatch.setattr(state, "__opts__", opts, raising=False)
    catalog[1]["instance"] = "LAB"
    files = {"tempdev": {"growth_mb": 2}}
    result = state.managed("label", {"files": files}, instance_name="LAB")
    assert result["name"] == "label" and result["result"] is None and result["changes"]
    opts["test"] = False
    catalog[0][0]["growth"] = 256
    result = state.managed("label", {"files": files}, instance_name="LAB")
    assert result["result"] is True and not result["changes"] and not catalog[2]
    catalog[0][0]["growth"] = 128
    assert state.managed("label", {"files": files}, instance_name="LAB")["result"] is False
    assert len(catalog[2]) == 1


@pytest.mark.parametrize("bad", [{"configured": 0}, {"current_pages": 1}, {"growth": -1},
                                 {"is_percent_growth": None}, {"physical_name": ""},
                                 {"file_id": 0}, {"max_size": -2}])
def test_invalid_catalog_rejected_before_writing(catalog, bad):
    catalog[0][0].update(bad)
    result = mod.manage({"files": {"tempdev": {"growth_mb": 2}}}, confirm=True)
    assert result["result"] is False and not catalog[2]


def test_error_after_possible_commit_is_not_success(catalog):
    rows, _, writes, connect = catalog
    cursor = connect.return_value.cursor.return_value
    execute = cursor.execute.side_effect

    def fail(sql, params):
        execute(sql, params)
        if "ALTER DATABASE" in sql:
            rows[0].update(growth=256)
            raise RuntimeError("secret")

    cursor.execute.side_effect = fail
    result = mod.manage({"files": {"tempdev": {"growth_mb": 2}}}, confirm=True)
    assert result["result"] is False and "secret" not in str(result)
    assert result["uncertain"] and result["observed"]["tempdev"]["growth_mb"]["new"] == 2
    assert result["changes"] == {} and result["status"] == "uncertain"
    assert len(writes) == 1


def test_reusable_tempdb(catalog):
    rows, _, writes, _ = catalog
    rows[0].update(growth=0)
    rows[1].update(configured=1023)
    inventory = mod.info()["item"]
    assert inventory["settings"] == {"files": {"tempdev": {"size_mb": 8}}}
    assert type(inventory["settings"]["files"]["tempdev"]["size_mb"]) is int
    assert inventory["metadata"]["omitted"]["templog"]["growth_mb"] == "percent"
    preview = mod.manage(settings=inventory["settings"], test=True)
    assert preview["result"] and not preview["changes"] and not writes
    assert preview["phase"] == "noop" and preview["mode"] == "preview"


def test_state_reports_only_confirmed_prefix(monkeypatch):
    from saltext.mssql.states import win_mssql_tempdb_mod as state

    confirmed = {"size_mb": {"old": 8, "new": 32}}
    observed = {"growth_mb": {"old": 1, "new": 2}}
    report = {"status": "uncertain", "result": False, "uncertain": True, "comment": "credential-secret",
              "observed": {"tempdev": observed}, "changes": {"files": {"tempdev": confirmed}}}
    monkeypatch.setattr(state, "__opts__", {"test": False}, raising=False)
    monkeypatch.setattr(state, "__salt__", {"win_mssql_tempdb.manage": lambda **kw: report}, raising=False)
    ret = state.managed("label", {"files": {"tempdev": {"size_mb": 32, "growth_mb": 2}}})
    assert ret["result"] is False and ret["changes"] == {"files": {"tempdev": confirmed}}
    assert "credential-secret" not in str(ret) and "growth_mb" in report["observed"]["tempdev"]


def test_unknown_growth_mode_not_exported(catalog):
    catalog[0][0]["is_percent_growth"] = None
    assert mod.info()["item"]["settings"] == {}

@pytest.mark.parametrize("settings", [None, {}, {"files": None}, {"tempdev": {"growth_mb": 2}}])
def test_invalid_settings(catalog, settings):
    assert mod.manage(settings, confirm=True)["status"] == "failed"
    catalog[-1].assert_not_called()
