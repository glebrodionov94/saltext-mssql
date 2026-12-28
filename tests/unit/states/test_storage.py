"""Local SQL storage plans: catalog fixture, no real SQL connection."""

from copy import deepcopy
from importlib.util import find_spec
from unittest.mock import MagicMock

import pytest


def test_storage_available():
    for package in ("modules.win_mssql_storage_mod", "states.win_mssql_storage_mod", "utils._storage"):
        assert find_spec("saltext.mssql." + package) is not None


@pytest.fixture
def catalog(monkeypatch):
    from saltext.mssql.modules import win_mssql_storage_mod as module
    from saltext.mssql.states import win_mssql_storage_mod as state
    from saltext.mssql.utils import _storage as storage

    conn = MagicMock()
    conn.cursor.return_value.nextset.return_value = False
    data = {
        "db": {"name": "Lab", "database_id": 9, "major": 16, "engine": 3,
               "state_desc": "ONLINE", "is_read_only": False, "source_database_id": None,
               "replica_id": None, "has_access": 1, "can_view": 1},
        "groups": [{"name": "PRIMARY", "data_space_id": 1, "type": "FG", "is_read_only": False, "is_default": True}],
        "files": [file_row(), file_row("log", 2, None)],
        "opts": {"test": True}, "module": module, "state": state, "conn": conn, "writes": [],
    }

    def query(connection, sql, params=()):
        assert connection is conn and sql.count("?") == len(params)
        if "sys.dm_os_file_exists" in sql:
            data.setdefault("path_probes", []).append((sql, params))
            rows = data.get("destination", [{"file_exists": 0, "file_is_a_directory": 0,
                                             "parent_directory_exists": 1, "used": 0, "can_view": 1}])
        elif "SERVERPROPERTY" in sql:
            rows = [data["db"]]
        elif "sys.dm_db_file_space_usage" in sql:
            data["probes"].append((sql, params))
            if "probe_error" in data:
                raise data["probe_error"]
            rows = data["usage"]
        elif "dm_db_log_info" in sql:
            data.setdefault("vlf_probes", []).append((sql, params))
            rows = data.get("log_info", [])
        elif "sys.database_files" in sql:
            rows = data["files"]
        elif "sys.filegroups" in sql:
            rows = data["groups"]
        else:
            raise AssertionError(sql)
        return {"rows": deepcopy(rows)}

    def execute(sql, params=()):
        data.setdefault("write_params", []).append(params)
        data["writes"].append(sql)
        if "apply" in data:
            data["apply"](sql)

    conn.cursor.return_value.execute.side_effect = execute
    monkeypatch.setattr(module, "__pillar__", {}, raising=False)
    monkeypatch.setattr(module, "connect", lambda *a: conn)
    monkeypatch.setattr(storage, "execute_query", query)
    monkeypatch.setattr(state, "__opts__", data["opts"], raising=False)
    monkeypatch.setattr(state, "__salt__", {"win_mssql_storage.manage": module.manage}, raising=False)
    return data


def file_row(name="data", file_id=1, group="PRIMARY"):
    suffix = ".ndf" if group else ".ldf"
    return {"name": name, "file_id": file_id, "filegroup_name": group,
            "type_desc": "ROWS" if group else "LOG", "physical_name": "D:\\SQL\\" + name + suffix,
            "state_desc": "ONLINE", "size": 1024, "max_size": -1, "growth": 128,
            "is_percent_growth": False, "is_media_read_only": False, "used_pages": 0, "is_read_only": False}


def test_inventory_and_growth(catalog):
    result = catalog["module"].info("Lab")
    assert result["result"] and result["item"]["state"]["default_filegroup"] == "PRIMARY"
    assert result["item"]["state"]["files"]["data"]["size_kb"] == 8192
    assert result["item"]["state"]["files"]["data"]["max_size_kb"] == "unlimited"
    assert result["item"]["state"]["files"]["data"]["growth"] == "1024KB"
    assert result["item"]["state"]["files"]["log"]["type"] == "log"
    assert not catalog["writes"]
    desired = {"data": {"size": "8MB", "growth": "1MB"}, "log": {"growth": "10%"}}
    managed = catalog["state"].managed
    preview = managed("Lab", settings={"files": desired})
    assert preview["result"] is None and not catalog["writes"]
    catalog["opts"]["test"] = False
    catalog["apply"] = lambda sql: catalog["files"][1].update(growth=10, is_percent_growth=True)
    assert managed("Lab", settings={"files": desired})["changes"] == preview["changes"]
    unchanged = managed("Lab", settings={"files": desired})
    assert unchanged["result"] is True and not unchanged["changes"]
    assert len(catalog["writes"]) == 1 and "FILEGROWTH = 10%" in catalog["writes"][0]
    catalog["conn"].cursor.return_value.nextset.assert_called_once()
    assert desired["data"]["growth"] == "1MB"


@pytest.mark.parametrize("db", [dict(engine=5), dict(engine=None), dict(major=13), dict(database_id=4),
                                dict(is_read_only=True), dict(source_database_id=7),
                                dict(state_desc="RESTORING"), dict(replica_id="ag"), dict(has_access=0)])
def test_unsupported_target(catalog, db):
    catalog["db"].update(db)
    catalog["opts"]["test"] = False
    result = catalog["state"].managed("Lab", settings={"files": {"data": {"growth": "25%"}}})
    assert result["result"] is False and not catalog["writes"]


@pytest.mark.parametrize("spec", [
    {"size": "4MB"}, {"max_size": "1MB"}, {"growth": "101%"}, {"growth": "3KB"},
    {"growth": "1MB) DROP DATABASE Lab"}, {"type": "log"}, {"filegroup": "missing"},
    {"physical_name": "D:/SQL/new.ndf"}, {"ensure": "absent"}, {"size": 3}, {"grow": "1MB"},
])
def test_preflight_even_when_first_change_is_valid(catalog, spec):
    catalog["opts"]["test"] = False
    result = catalog["state"].managed("Lab", settings={"files": {"log": {"growth": "2MB"}, "data": spec}}, allow_remove=True)
    assert result["result"] is False and not catalog["writes"]


def new_layout():
    return {"filegroups": {"Reports": {}}, "default_filegroup": "Reports",
            "files": {"report": {"physical_name": "D:/SQL/report.ndf", "filegroup": "Reports",
                                 "size": "8MB", "growth": "1MB", "max_size": "1GB"}}}


def add_group(catalog):
    catalog["groups"].append({"name": "Reports", "data_space_id": 2, "type": "FG", "is_default": False, "has_references": 0,
                              "is_read_only": False})


def test_group_file_default_order(catalog, monkeypatch):
    from saltext.mssql.utils import _storage

    monkeypatch.setattr(_storage, "check_destination", lambda path: None, raising=False)
    desired = new_layout()
    managed = catalog["state"].managed
    preview = managed("Lab", settings=desired)
    assert preview["result"] is None and not catalog["writes"]

    def apply(sql):
        if "ADD FILEGROUP" in sql:
            add_group(catalog)
        elif "ADD FILE (" in sql:
            row = file_row("report", 3, "Reports")
            row["max_size"] = 131072
            catalog["files"].append(row)
        elif "DEFAULT" in sql:
            for group in catalog["groups"]:
                group["is_default"] = group["name"] == "Reports"

    catalog["apply"] = apply
    catalog["opts"]["test"] = False
    result = managed("Lab", settings=desired)
    assert result["result"] is True and result["changes"] == preview["changes"]
    assert managed("Lab", settings=desired)["changes"] == {}
    group, file, default = catalog["writes"]
    assert group.endswith("ADD FILEGROUP [Reports]")
    assert "MAXSIZE = 1048576KB" in file and file.endswith("TO FILEGROUP [Reports]")
    assert default.endswith("MODIFY FILEGROUP [Reports] DEFAULT")


def test_partial_failure_and_ignored_writes(catalog, monkeypatch):
    from saltext.mssql.utils import _storage

    monkeypatch.setattr(_storage, "check_destination", lambda path: None, raising=False)
    catalog["opts"]["test"] = False

    def apply(sql):
        if "ADD FILEGROUP" in sql:
            add_group(catalog)
        else:
            raise RuntimeError("driver secret")

    catalog["apply"] = apply
    result = catalog["state"].managed("Lab", settings=new_layout())
    assert result["result"] is False and result["changes"] == {"filegroups": {"Reports": {"old": None, "new": "Reports"}}}
    assert len(catalog["writes"]) == 2 and "driver secret" not in str(result)
    assert "report" in result["comment"]
    catalog.pop("apply")
    result = catalog["state"].managed("Lab", settings=new_layout())
    assert not result["result"] and not result["changes"] and "Readback" in result["comment"]


@pytest.mark.parametrize("path", [r"\\host\share\r.ndf", "D:/SQL/../r.ndf", "D:r.ndf", "D:/r.ndf:ads",
                                  "D:/SQL/con.ndf", "D:/SQL/aux.ndf", "D:/SQL/r.ndf.", "D:/SQL/r.exe", "r.ndf",
                                  "D:/SQL /r.ndf", "D:/SQL/data.ndf", "https://bucket/a.ndf"])
def test_unsafe_or_duplicate_paths(catalog, monkeypatch, path):
    from saltext.mssql.utils import _storage

    monkeypatch.setattr(_storage, "check_destination", lambda path: None, raising=False)
    layout = new_layout()
    layout["files"]["report"]["physical_name"] = path
    result = catalog["state"].managed("Lab", settings=layout)
    assert result["result"] is False and not catalog["writes"]
    assert "path" in result["comment"].lower()


@pytest.fixture
def unused_ndf(catalog):
    add_group(catalog)
    row = file_row("report", 3, "Reports")
    row.update(size=2048, used_pages=8)
    catalog["files"].append(row)
    catalog["probes"] = []
    catalog["usage"] = [{"allocated_extent_page_count": 8, "mixed_extent_page_count": 0,
                         "allocation_units": 0, "can_view": 1}]
    return catalog


@pytest.mark.parametrize("drift", ["matched", "replaced", "read_only", "offline", "growth"])
def test_refresh_default_before_write(unused_ndf, monkeypatch, drift):
    from saltext.mssql.utils import _storage

    catalog = unused_ndf
    snapshot = _storage.snapshot

    def concurrent_change(conn, name):
        initial = snapshot(conn, name)
        monkeypatch.setattr(_storage, "snapshot", snapshot)
        if drift == "matched":
            for group in catalog["groups"]:
                group["is_default"] = group["name"] == "Reports"
        elif drift == "replaced":
            catalog["groups"][1]["data_space_id"] = 7
        elif drift == "read_only":
            catalog["groups"][1]["is_read_only"] = True
        elif drift == "growth":
            catalog["files"][0]["growth"] = 256
        else:
            catalog["files"][-1]["state_desc"] = "OFFLINE"
        return initial

    monkeypatch.setattr(_storage, "snapshot", concurrent_change)
    catalog["opts"]["test"] = False
    result = catalog["state"].managed("Lab", settings={"default_filegroup": "Reports", "files": {"data": {"growth": "1MB"}}})
    assert not catalog["writes"] and not result["changes"]
    assert result["result"] is (drift == "matched")


def test_metadata_only_file_then_group(unused_ndf):
    catalog = unused_ndf
    managed = catalog["state"].managed
    files = {"report": {"ensure": "absent"}}
    groups = {"Reports": {"ensure": "absent"}}
    assert managed("Lab", settings={"files": files, "filegroups": groups}, allow_remove=True)["result"] is False
    preview = managed("Lab", settings={"files": files}, allow_remove=True)
    assert preview["result"] is None and not catalog["writes"]
    assert preview["changes"] == {"files": {"report": {"old": r"D:\SQL\report.ndf", "new": None}}}
    (sql, params), = catalog["probes"]
    assert "sys.allocation_units" in sql and "VIEW DEFINITION" in sql
    assert "mixed_extent_page_count" in sql and "allocated_extent_page_count" in sql
    assert "f.physical_name = ?" in sql and "f.type = 0" in sql
    assert params == (3, "report", "Reports", 8, r"D:\SQL\report.ndf")
    catalog["opts"]["test"] = False
    catalog["apply"] = lambda sql: catalog["files"].pop()
    applied = managed("Lab", settings={"files": files}, allow_remove=True)
    assert applied["result"] is True and applied["changes"] == preview["changes"]
    assert managed("Lab", settings={"files": files}, allow_remove=True)["changes"] == {}
    assert len(catalog["probes"]) == 2
    catalog["apply"] = lambda sql: catalog["groups"].pop()
    assert managed("Lab", settings={"filegroups": groups}, allow_remove=True)["result"] is True
    file_sql, group_sql = catalog["writes"]
    assert file_sql.endswith("ALTER DATABASE [Lab] REMOVE FILE [report]")
    assert group_sql.endswith("ALTER DATABASE [Lab] REMOVE FILEGROUP [Reports]")
    assert "THROW" in group_sql and "data_space_id" in group_sql
    assert catalog["write_params"][-1] == (9, 2, "Reports")


def assert_removal_refused(catalog, flag=True):
    for test in (True, False):
        catalog["opts"]["test"] = test
        result = catalog["state"].managed("Lab", settings={"files": {"report": {"ensure": "absent"}}}, allow_remove=flag)
        assert result["result"] is False and not result["changes"]
        assert not catalog["writes"]


@pytest.mark.parametrize("pages", [0, 8])
@pytest.mark.parametrize("case", ["primary", "default", "shared", "referenced", "unknown",
                                   "readonly", "offline", "readonly_group"])
def test_protected_data_file(unused_ndf, pages, case):
    catalog = unused_ndf
    file = catalog["files"][-1]
    group = catalog["groups"][-1]
    file["used_pages"] = pages
    if case == "primary":
        file["filegroup_name"] = "PRIMARY"
    elif case == "default":
        catalog["groups"][0]["is_default"] = False
        group["is_default"] = True
    elif case == "shared":
        catalog["files"].append(file_row("other", 4, "Reports"))
    elif case in ("referenced", "unknown"):
        group["has_references"] = 1 if case == "referenced" else None
    elif case == "readonly":
        file["is_read_only"] = True
    elif case == "offline":
        file["state_desc"] = "OFFLINE"
    else:
        group["is_read_only"] = True
    assert_removal_refused(catalog)
    assert not catalog["probes"]


@pytest.mark.parametrize("pages", [0, 8])
@pytest.mark.parametrize("change", [
    {"allocation_units": 1}, {"allocation_units": None}, {"allocation_units": False},
    {"can_view": 0}, {"can_view": None}, {"mixed_extent_page_count": "0"},
    {"mixed_extent_page_count": 8}, {"mixed_extent_page_count": None},
    {"allocated_extent_page_count": 16}, {"allocated_extent_page_count": None},
    "missing", "duplicate", "incomplete",
])
def test_ambiguous_or_populated_file(unused_ndf, pages, change):
    catalog = unused_ndf
    catalog["files"][-1]["used_pages"] = pages
    usage = catalog["usage"]
    usage[0]["allocated_extent_page_count"] = pages
    if change == "missing":
        usage.clear()
    elif change == "duplicate":
        usage.append(usage[0])
    elif change == "incomplete":
        del usage[0]["allocation_units"]
    else:
        usage[0].update(change)
    assert_removal_refused(catalog)


@pytest.mark.parametrize("pages", [None, -1, 1, 7, 9, 16, False])
def test_unrecognized_space_used(unused_ndf, pages):
    unused_ndf["files"][-1]["used_pages"] = pages
    assert_removal_refused(unused_ndf)
    assert not unused_ndf["probes"]


@pytest.mark.parametrize("flag", [None, 0, 1, False, "True", "false"])
def test_metadata_removal_needs_literal_consent(unused_ndf, flag):
    assert_removal_refused(unused_ndf, flag)
    assert not unused_ndf["probes"]


def test_allocation_read_failure_is_not_an_empty_file(unused_ndf):
    unused_ndf["probe_error"] = RuntimeError("driver secret")
    result = unused_ndf["module"].manage("Lab", settings={"files": {"report": {"ensure": "absent"}}}, allow_remove=True, test=False, confirm=True)
    assert result["result"] is False and not result["changes"] and not unused_ndf["writes"]
    assert "allocation" in result["error"]["message"].lower() and "driver secret" not in str(result)


def test_guarded_cleanup(unused_ndf):
    catalog = unused_ndf
    catalog["usage"][0]["allocated_extent_page_count"] = 0
    catalog["opts"]["test"] = False
    managed = catalog["state"].managed
    file = {"report": {"ensure": "absent"}}
    group = {"Reports": {"ensure": "absent"}}
    assert managed("Lab", settings={"filegroups": group}, allow_remove=True)["result"] is False
    for flag in (1, "True", False):
        assert managed("Lab", settings={"files": file}, allow_remove=flag)["result"] is False
    catalog["files"][-1]["used_pages"] = 1
    assert managed("Lab", settings={"files": file}, allow_remove=True)["result"] is False
    assert not catalog["writes"]
    catalog["files"][-1]["used_pages"] = 0
    catalog["apply"] = lambda sql: catalog["files"].pop()
    assert managed("Lab", settings={"files": file}, allow_remove=True)["result"] is True
    assert managed("Lab", settings={"files": file}, allow_remove=True)["changes"] == {}
    catalog["apply"] = lambda sql: catalog["groups"].pop()
    assert managed("Lab", settings={"filegroups": group}, allow_remove=True)["result"] is True
    assert managed("Lab", settings={"filegroups": group}, allow_remove=True)["changes"] == {}
    file_sql, group_sql = catalog["writes"]
    assert file_sql.endswith("ALTER DATABASE [Lab] REMOVE FILE [report]")
    assert group_sql.endswith("ALTER DATABASE [Lab] REMOVE FILEGROUP [Reports]")
    assert "THROW" in group_sql and "data_space_id" in group_sql
    assert catalog["write_params"][-1] == (9, 2, "Reports")


def test_log_add_remove_and_active_vlf(catalog, monkeypatch):
    from saltext.mssql.utils import _storage

    monkeypatch.setattr(_storage, "check_destination", lambda path: None, raising=False)
    catalog["opts"]["test"] = False
    managed = catalog["state"].managed
    desired = {"log2": {"type": "log", "physical_name": "D:/SQL/log2.ldf", "size": "8MB"}}
    catalog["apply"] = lambda sql: catalog["files"].append(file_row("log2", 3, None))
    assert managed("Lab", settings={"files": desired})["result"] is True
    assert managed("Lab", settings={"files": desired})["changes"] == {}
    assert "ADD LOG FILE" in catalog["writes"][0]
    catalog["log_info"] = [{"active": 1}]
    drop = {"log2": {"ensure": "absent"}}
    assert managed("Lab", settings={"files": drop}, allow_remove=True)["result"] is False
    sql, params = catalog["vlf_probes"][0]
    assert "CASE WHEN vlf_active = 0 THEN 0 ELSE 1 END" in sql
    assert "sys.database_files" in sql and params == (3, "log2", r"D:\SQL\log2.ldf")
    catalog["log_info"] = [{"active": 0}]
    catalog["apply"] = lambda sql: catalog["files"].pop()
    assert managed("Lab", settings={"files": drop}, allow_remove=True)["result"] is True
    assert managed("Lab", settings={"files": {"log": {"ensure": "absent"}}}, allow_remove=True)["result"] is False
    assert len(catalog["writes"]) == 2


def test_local_path_preflight():
    import os
    from pathlib import Path
    from saltext.mssql.utils import _storage

    if os.name == "nt":
        target = Path.cwd() / "storage_path_check.ndf"
        _storage.check_destination(str(target))
        assert not target.exists()
        with pytest.raises(_storage.Refusal, match="occupied"):
            _storage.check_destination(str(Path(__file__).absolute()))
    else:
        with pytest.raises(_storage.Refusal, match="Windows"):
            _storage.check_destination("D:/SQL/new.ndf")


def test_fixed_growth_size_and_upper_bound(catalog):
    catalog["opts"]["test"] = False
    managed = catalog["state"].managed
    desired = {"data": {"size": "16MB", "growth": "0KB", "max_size": "128MB"}}
    catalog["apply"] = lambda sql: catalog["files"][0].update(size=2048, growth=0, max_size=16384)
    assert managed("Lab", settings={"files": desired})["result"] is True
    assert managed("Lab", settings={"files": desired})["changes"] == {}
    assert "SIZE = 16384KB, MAXSIZE = 131072KB, FILEGROWTH = 0KB" in catalog["writes"][0]
    catalog["db"]["engine"] = 4
    assert managed("Lab", settings={"files": {"data": {"size": "11GB", "max_size": "unlimited"}}})["result"] is False
    assert len(catalog["writes"]) == 1


def test_loader_and_confirmation(catalog, monkeypatch):
    module = catalog["module"]
    monkeypatch.setattr(module, "is_windows", lambda: False)
    assert module.__virtual__()[0] is False
    assert catalog["state"].__virtual__() == "win_mssql_storage"
    for test, confirm in ((False, 1), (False, "true"), ("false", True)):
        assert module.manage("Lab", settings={"files": {"data": {"growth": "1MB"}}}, test=test, confirm=confirm)["result"] is False
    assert not catalog["writes"]


def test_filegroup_with_references_is_not_empty(catalog):
    add_group(catalog)
    catalog["groups"][-1]["has_references"] = 1
    catalog["opts"]["test"] = False
    result = catalog["state"].managed("Lab", settings={"filegroups": {"Reports": {"ensure": "absent"}}}, allow_remove=True)
    assert not result["result"] and not catalog["writes"]


def test_reject_case_collisions_and_invalid_growth_without_writing(catalog):
    managed = catalog["state"].managed
    catalog["opts"]["test"] = False
    for spec in ({"DATA": {}, "data": {}}, {"data": {"growth": "15TB"}},
                 {"data": {"growth": "2GB", "max_size": "1GB"}}):
        assert managed("Lab", settings={"files": spec})["result"] is False
    assert not catalog["writes"]


def test_disallow_conflicting_default_and_removed_group(catalog):
    add_group(catalog)
    managed = catalog["state"].managed
    result = managed("Lab", settings={"filegroups": {"Reports": {"ensure": "absent"}}, "default_filegroup": "Reports"}, allow_remove=True)
    assert result["result"] is False and not catalog["writes"]


def test_storage_rejects_unmanaged_default_file_loss(catalog):
    add_group(catalog)
    catalog["groups"][0]["is_default"] = False
    catalog["groups"][-1]["is_default"] = True
    catalog["files"].append(file_row("report", 3, "Reports"))
    result = catalog["state"].managed("Lab", settings={"files": {"report": {"ensure": "absent"}}}, allow_remove=True)
    assert result["result"] is False and not catalog["writes"]


def test_deferred_sql_error_is_not_success(catalog):
    catalog["conn"].cursor.return_value.nextset.side_effect = RuntimeError("SQL text")
    result = catalog["module"].manage("Lab", settings={"files": {"data": {"growth": "2MB"}}}, test=False, confirm=True)
    assert not result["result"] and result["changes"] == {} and "SQL text" not in str(result)
    assert len(catalog["writes"]) == 1
    catalog["conn"].close.assert_called_once()


@pytest.mark.parametrize("drift", [dict(file_id=8), dict(file_guid="replacement"),
                                   dict(physical_name=r"D:\SQL\other.ldf")])
def test_storage_guard_rejects_replaced_file_despite_matching_growth(catalog, drift):
    catalog["files"][1]["file_guid"] = "original"
    catalog["opts"]["test"] = False
    catalog["apply"] = lambda sql: catalog["files"][1].update(growth=256, **drift)
    result = catalog["state"].managed("Lab", settings={"files": {"log": {"growth": "2MB"}}})
    assert result["result"] is False and not result["changes"]
    assert "identity" in result["comment"] and len(catalog["writes"]) == 1


def test_storage_guard_rename_is_not_removal(unused_ndf):
    catalog = unused_ndf
    catalog["opts"]["test"] = False
    catalog["apply"] = lambda sql: catalog["files"][-1].update(name="renamed")
    result = catalog["state"].managed("Lab", settings={"files": {"report": {"ensure": "absent"}}}, allow_remove=True)
    assert result["result"] is False and not result["changes"]
    assert "identity" in result["comment"] and len(catalog["writes"]) == 1


def test_storage_guard_group_replacement_blocks_drop(catalog):
    add_group(catalog)
    catalog["groups"][-1]["data_space_id"] = 2
    catalog["opts"]["test"] = False

    def apply(sql):
        if "MODIFY FILE" in sql:
            catalog["files"][0].update(growth=256)
            catalog["groups"][-1]["data_space_id"] = 3
        else:
            catalog["groups"].pop()

    catalog["apply"] = apply
    result = catalog["state"].managed("Lab", settings={"files": {"data": {"growth": "2MB"}}, "filegroups": {"Reports": {"ensure": "absent"}}}, allow_remove=True)
    assert len(catalog["writes"]) == 1
    assert result["result"] is False and "identity" in result["comment"]


def test_storage_guard_add_uses_planned_default(catalog, monkeypatch):
    from saltext.mssql.utils import _storage

    monkeypatch.setattr(_storage, "check_destination", lambda path: None)
    add_group(catalog)
    catalog["opts"]["test"] = False
    catalog["apply"] = lambda sql: catalog["files"].append(file_row("new", 3, "Reports"))
    files = {"new": {"size": "8MB", "physical_name": "D:/SQL/new.ndf"}}
    result = catalog["state"].managed("Lab", settings={"files": files})
    assert catalog["writes"][0].endswith("TO FILEGROUP [PRIMARY]")
    assert result["result"] is False and not result["changes"]
    assert "Readback" in result["comment"]


def test_storage_guard_keep_verified_progress_when_next_path_taken(catalog, monkeypatch):
    from saltext.mssql.utils import _storage

    def destination(path):
        if catalog["writes"]:
            raise _storage.Refusal("File path is already occupied")

    monkeypatch.setattr(_storage, "check_destination", destination)
    catalog["opts"]["test"] = False
    catalog["apply"] = lambda sql: add_group(catalog)
    result = catalog["state"].managed("Lab", settings=new_layout())
    assert result["result"] is False and "occupied" in result["comment"]
    assert result["changes"] == {"filegroups": {"Reports": {"old": None, "new": "Reports"}}}
    assert len(catalog["writes"]) == 1


@pytest.mark.parametrize("drift", [{"used": 1}, {"can_view": None}, {"file_exists": 1},
                                   {"file_is_a_directory": 1}, {"parent_directory_exists": 0},
                                   {"used": False}, {"used": None}, None])
def test_storage_guard_new_path_requires_server_evidence(catalog, monkeypatch, drift):
    from saltext.mssql.utils import _storage

    monkeypatch.setattr(_storage, "check_destination", lambda path: None)
    clear = {"file_exists": 0, "file_is_a_directory": 0, "parent_directory_exists": 1,
             "used": 0, "can_view": 1}
    catalog["destination"] = [] if drift is None else [{**clear, **drift}]
    for test in (False, True):
        catalog["opts"]["test"] = test
        result = catalog["state"].managed("Lab", settings=new_layout())
        assert not catalog["writes"]
        assert result["result"] is False and "path" in result["comment"]
    sql, params = catalog["path_probes"][0]
    assert "sys.master_files" in sql and "VIEW ANY DEFINITION" in sql
    assert params == (r"D:\SQL\report.ndf",) * 2


@pytest.mark.parametrize("case", ["unknown_vlf", "offline_survivor", "readonly_survivor"])
def test_storage_guard_log_deletion_evidence(catalog, case):
    catalog["files"].append(file_row("log2", 3, None))
    catalog["log_info"] = [{"active": False if case == "unknown_vlf" else 0}]
    if case == "offline_survivor":
        catalog["files"][1]["state_desc"] = "OFFLINE"
    if case == "readonly_survivor":
        catalog["files"][1]["is_read_only"] = True
    catalog["opts"]["test"] = False
    catalog["apply"] = lambda sql: catalog["files"].pop()
    result = catalog["state"].managed("Lab", settings={"files": {"log2": {"ensure": "absent"}}}, allow_remove=True)
    assert not catalog["writes"]
    assert result["result"] is False and not result["changes"]


@pytest.mark.parametrize("drift", [dict(file_id=2), dict(name="log"),
                                   dict(physical_name="d:/sql/LOG.ldf")])
def test_storage_guard_ambiguous_drop_identity(catalog, drift):
    row = file_row("extra", 3, None)
    row.update(drift)
    catalog["files"].append(row)
    catalog["files"].append(file_row("retained", 4, None))
    catalog["log_info"] = [{"active": 0}]
    catalog["opts"]["test"] = False
    result = catalog["state"].managed("Lab", settings={"files": {row["name"]: {"ensure": "absent"}}}, allow_remove=True)
    assert not catalog["writes"]
    assert result["result"] is False and "identity" in result["comment"]


def test_storage_guard_disabled_max_allows_exact_size_repeat_not_growth(catalog):
    catalog["files"][0].update(max_size=0, growth=0)
    catalog["opts"]["test"] = False
    managed = catalog["state"].managed
    result = managed("Lab", settings={"files": {"data": {"size": "8MB", "growth": "0KB"}}})
    assert result["result"] is True and not result["changes"] and not catalog["writes"]
    assert managed("Lab", settings={"files": {"data": {"size": "16MB"}}})["result"] is False
    assert not catalog["writes"]


@pytest.mark.parametrize("growth", ["2MB", "10%"])
def test_storage_guard_disabled_max_requires_explicit_enable(catalog, growth):
    catalog["files"][0].update(max_size=0, growth=0)
    catalog["opts"]["test"] = False
    managed = catalog["state"].managed
    result = managed("Lab", settings={"files": {"data": {"growth": growth}}})
    assert not catalog["writes"]
    assert result["result"] is False and "max_size" in result["comment"]
    catalog["opts"]["test"] = True
    result = managed("Lab", settings={"files": {"data": {"growth": growth, "max_size": "64MB"}}})
    assert result["result"] is None and not catalog["writes"]


@pytest.mark.parametrize("drift", [dict(state_desc="OFFLINE"), dict(is_read_only=True)])
def test_storage_guard_default_requires_writable_data(catalog, drift):
    add_group(catalog)
    row = file_row("report", 3, "Reports")
    row.update(drift)
    catalog["files"].append(row)
    catalog["opts"]["test"] = False
    result = catalog["state"].managed("Lab", settings={"default_filegroup": "Reports"})
    assert not catalog["writes"]
    assert result["result"] is False and "Default group" in result["comment"]


def test_storage_guard_cannot_drop_group_without_reference_visibility(catalog):
    add_group(catalog)
    catalog["db"]["can_view"] = 0
    catalog["opts"]["test"] = False
    result = catalog["state"].managed("Lab", settings={"filegroups": {"Reports": {"ensure": "absent"}}}, allow_remove=True)
    assert not catalog["writes"]
    assert result["result"] is False and "VIEW DEFINITION" in result["comment"]


@pytest.mark.parametrize("action", ["modify", "remove"])
def test_storage_guard_write_batch_checks_pinned_file(unused_ndf, action):
    catalog = unused_ndf
    catalog["files"][-1]["file_guid"] = "original"
    catalog["opts"]["test"] = False
    spec = {"ensure": "absent"} if action == "remove" else {"growth": "2MB"}
    result = catalog["state"].managed("Lab", settings={"files": {"report": spec}}, allow_remove=True)
    sql, = catalog["writes"]
    assert "THROW" in sql and sql.index("THROW") < sql.index("ALTER DATABASE")
    assert "DB_ID() = ?" in sql and "file_guid" in sql and "physical_name" in sql
    assert catalog["write_params"] == [(9, 3, "report", r"D:\SQL\report.ndf", "original", 2)]
    assert result["result"] is False and not result["changes"]


def test_storage_guard_log_engine_ceiling_repeats_without_write(catalog):
    catalog["opts"]["test"] = False
    managed = catalog["state"].managed
    catalog["files"][1]["max_size"] = 4096
    files = {"log": {"max_size": "unlimited"}}
    catalog["apply"] = lambda sql: catalog["files"][1].update(max_size=268435456)
    assert managed("Lab", settings={"files": files})["result"] is True
    repeat = managed("Lab", settings={"files": files})
    assert repeat["result"] is True and not repeat["changes"]
    assert len(catalog["writes"]) == 1 and "MAXSIZE = UNLIMITED" in catalog["writes"][0]
    assert catalog["write_params"] == [(9, 2, "log", r"D:\SQL\log.ldf", "", 0)]


def test_independent_defaults_and_strict_members(catalog):
    api = catalog["module"]
    add_group(catalog)
    catalog["groups"][1].update(type="FD", is_default=True)
    result = api.info("Lab")
    assert result["item"]["state"]["default_filegroup"] == "PRIMARY" and result["item"]["state"]["filegroups"]["Reports"]["is_default"]
    assert not api.manage("Lab", settings={"default_filegroup": "Reports"})["result"]
    catalog["groups"][1].update(type="FG")
    assert not api.info("Lab")["result"]
    catalog["groups"][1].update(is_default=False)
    catalog["files"].extend([file_row("x", 3, "Reports"), file_row("y", 4, "Reports")])
    catalog["files"][-1]["is_media_read_only"] = True
    assert not api.manage("Lab", settings={"default_filegroup": "Reports"})["result"]
    assert not catalog["writes"]


def test_size_floor_and_reusable_storage(catalog):
    api = catalog["module"]
    args = api.info("Lab")["item"]["settings"]
    assert args["files"]["data"]["min_size"] == "8192KB"
    catalog["files"][0].update(size=2048)
    assert api.manage("Lab", settings=args, test=False, confirm=True)["result"] is True
    assert not catalog["writes"]
    args["files"]["data"]["growth"] = "2MB"
    assert set(api.manage("Lab", settings=args)["plan"]["files"]["data"]) == {"growth"}
    args["files"]["data"]["size"] = "16MB"
    assert api.manage("Lab", settings=args)["result"] is False
    assert api.manage("Lab", settings={"files": {"data": {"growth": "1MB"}}}, confirm=1)["result"] is False
    assert not catalog["writes"]


def test_storage_bad_provider(catalog):
    state = catalog["state"]
    for value in (None, {"result": True}, {"result": 1, "changes": {}},
                  {"result": True, "changes": {}, "error": "credential-secret"},
                  {"result": False, "changes": {}, "error": "credential-secret"},
                  RuntimeError("credential-secret")):
        state.__salt__["win_mssql_storage.manage"] = MagicMock(side_effect=[value])
        ret = state.managed("Lab", settings={"files": {"data": {"growth": "1MB"}}})
        assert ret["result"] is False and ret["changes"] == {} and "credential-secret" not in str(ret)


def test_storage_unconfirmed_readback(catalog):
    api = catalog["module"]
    files = {"data": {"growth": "2MB"}}
    assert api.manage("Lab", {"files": files})["phase"] == "preview"
    ret = api.manage("Lab", {"files": files}, test=False, confirm=True)
    assert ret["result"] is False and ret["phase"] == "verify" and ret["uncertain"]
    assert len(catalog["writes"]) == 1 and not ret["changes"]


@pytest.mark.parametrize("ok", [True, False])
def test_invalid_step_payload_is_not_a_confirmed_diff(catalog, ok):
    catalog["opts"]["test"] = False
    state = catalog["state"]
    state.__salt__["win_mssql_storage.manage"] = MagicMock(return_value={
        "result": ok, "status": "applied" if ok else "partial", "comment": "changed",
        "changes": {"files": {"data": {"error": "credential-secret"}}},
    })
    result = state.managed("Lab", settings={"files": {"data": {"growth": "2MB"}}})
    assert result["result"] is False and not result["changes"] and "credential-secret" not in str(result)


def test_storage_rejects_recycled_default_id(catalog):
    add_group(catalog)
    catalog["groups"][1]["data_space_id"] = 0
    catalog["files"].append(file_row("secondary", 3, "Reports"))
    assert not catalog["module"].manage("Lab", settings={"default_filegroup": "Reports"})["result"]
    assert not catalog["writes"]

@pytest.mark.parametrize("settings", [None, {"files": None}, {"default_filegroup": None}, {"unexpected": True}])
def test_invalid_storage_settings(catalog, settings):
    result = catalog["module"].manage("Lab", settings=settings, test=False, confirm=True)
    assert result["status"] == "failed" and not catalog["writes"]
