"""Offline inventory and state tests. No SQL connections."""

from copy import deepcopy
from importlib.util import find_spec
from unittest.mock import MagicMock

import pytest


def test_options_loaders(monkeypatch):
    for kind in ("modules", "states"):
        assert find_spec(f"saltext.mssql.{kind}.win_mssql_database_options_mod") is not None
    from saltext.mssql.modules import win_mssql_database_options_mod as module
    from saltext.mssql.states import win_mssql_database_options_mod as state

    monkeypatch.setattr(module, "is_windows", lambda: False)
    monkeypatch.setattr(state, "__salt__", {}, raising=False)
    assert module.__virtual__()[0] is False and state.__virtual__()[0] is False
    monkeypatch.setattr(module, "is_windows", lambda: True)
    monkeypatch.setattr(state, "__salt__", {"win_mssql_database_options.manage": module.manage})
    assert module.__virtual__() == state.__virtual__() == "win_mssql_database_options"


@pytest.fixture
def lab(monkeypatch):
    from saltext.mssql.modules import win_mssql_database_options_mod as module
    from saltext.mssql.states import win_mssql_database_options_mod as state
    from saltext.mssql.utils import _database_options as options

    conn = MagicMock()
    conn.cursor.return_value.nextset.return_value = False
    data = {
        "db": {
            "name": "L]ab",
            "database_id": 9,
            "created": "2026-01-02",
            "version": "15.0.2000.5",
            "engine": 2,
            "state_desc": "ONLINE",
            "is_read_only": False,
            "source_database_id": None,
            "replica_id": None,
            "metadata_visible": 1,
            "is_distributor": False,
            "ledger": False,
            "has_control": 1,
            "can_alter": 1,
            "can_scope": 1,
            "compatibility_level": 150,
            "auto_create_statistics": True,
            "auto_update_statistics": True,
            "auto_update_statistics_async": False,
            "is_incremental": False,
            "page_verify": "CHECKSUM",
            "snapshot_isolation": "OFF",
            "read_committed_snapshot": False,
            "fulltext_installed": 0,
            "filestream_level": 0,
            "can_create_catalog": 0,
        },
        "scoped": [
            {"name": "MAXDOP", "value": 0},
            {"name": "PARAMETER_SNIFFING", "value": 1},
            {"name": "QUERY_OPTIMIZER_HOTFIXES", "value": 0},
            {"name": "LEGACY_CARDINALITY_ESTIMATION", "value": 0},
        ],
        "groups": [
            {
                "name": "PRIMARY",
                "type": "FG",
                "is_default": True,
                "is_read_only": False,
                "online": 1,
            }
        ],
        "catalogs": [],
        "tracking": [],
        "writes": [],
        "opts": {"test": True},
        "module": module,
        "state": state,
        "conn": conn,
    }

    def query(connection, sql, params=()):
        assert connection is conn and sql.count("?") == len(params)
        if "is_ledger_on" in sql:
            assert int(data["db"]["version"].split(".")[0]) >= 16
            rows = [{"ledger": data["db"]["ledger"]}]
        elif "sys.databases" in sql:
            assert params == ("L]ab",) and "DB_ID()" in sql
            rows = [{k: v for k, v in data["db"].items() if k != "ledger"}]
        elif "sys.database_scoped_configurations" in sql:
            assert "CONVERT(int" in sql
            rows = data["scoped"]
        elif "sys.change_tracking_databases" in sql:
            rows = data["tracking"]
        elif "sys.filegroups" in sql:
            rows = data["groups"]
        elif "sys.fulltext_catalogs" in sql:
            rows = data["catalogs"]
        else:
            raise AssertionError(sql)
        return {"rows": deepcopy(rows)}

    def write(sql):
        data["writes"].append(sql)
        if "apply" in data:
            data["apply"](sql)

    conn.cursor.return_value.execute.side_effect = write
    data["connect"] = MagicMock(return_value=conn)
    monkeypatch.setattr(module, "__pillar__", {}, raising=False)
    monkeypatch.setattr(module, "connect", data["connect"])
    monkeypatch.setattr(options, "execute_query", query)
    monkeypatch.setattr(state, "__opts__", data["opts"], raising=False)
    monkeypatch.setattr(
        state, "__salt__", {"win_mssql_database_options.manage": module.manage}, raising=False
    )
    return data


@pytest.mark.parametrize("major", [14, 15, 16, 17])
def test_compatibility_inventory(lab, major):
    lab["db"].update(version=f"{major}.0.2000.5", compatibility_level=major * 10)
    result = lab["module"].info("L]ab", instance_name="DEV")
    assert result["result"] is True
    assert result["compatibility_levels"] == list(range(100, major * 10 + 1, 10))
    assert result["properties"]["compatibility_level"] == major * 10
    assert result["properties"]["snapshot_isolation"] == "OFF"
    assert result["properties"]["ledger"] is (False if major >= 16 else None)
    assert result["database"]["version"] == lab["db"]["version"]
    lab["connect"].assert_called_once_with("DEV", {}, 15, "L]ab")
    lab["conn"].close.assert_called_once()
    assert not lab["writes"]


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"unknown_secret": 1},
        {"compatibility_level": True},
        {"compatibility_level": 140.5},
        {"compatibility_level": 149},
        {"compatibility_level": 160},
        {"compatibility_level": "140"},
    ],
)
def test_invalid_plan(lab, bad):
    result = lab["module"].manage("L]ab", bad, test=False, confirm=True)
    assert result["result"] is False and "unknown_secret" not in str(result)
    assert not result["changes"] and not lab["writes"]


@pytest.mark.parametrize(
    "db",
    [
        dict(version=None),
        dict(version="15.0.1000.1"),
        dict(version="18.0.2000.0"),
        dict(engine=5),
        dict(engine=None),
        dict(name="l]ab"),
        dict(database_id=4),
        dict(state_desc="OFFLINE"),
        dict(is_read_only=True),
        dict(source_database_id=8),
        dict(replica_id="ag"),
        dict(has_control=0),
        dict(can_alter=None),
    ],
)
def test_unsupported_target(lab, db):
    lab["db"].update(db)
    for test in (True, False):
        result = lab["module"].manage("L]ab", {"compatibility_level": 140}, test=test, confirm=True)
        assert result["result"] is False and not result["changes"]
    assert not lab["writes"]


@pytest.mark.parametrize(
    "test,confirm", [(False, False), (False, 1), (False, "true"), (0, True), (None, True)]
)
def test_explicit_consent(lab, test, confirm):
    result = lab["module"].manage("L]ab", {"compatibility_level": 140}, test=test, confirm=confirm)
    assert result["result"] is False and not lab["writes"]
    lab["connect"].assert_not_called()


def test_state_lifecycle(lab):
    managed = lab["state"].managed
    desired = {"compatibility_level": 140}
    preview = managed("L]ab", desired)
    assert preview["result"] is None
    assert preview["changes"] == {"compatibility_level": {"old": 150, "new": 140}}
    lab["opts"]["test"] = False
    assert managed("L]ab", desired)["result"] is False
    assert not lab["writes"]
    lab["apply"] = lambda sql: lab["db"].update(compatibility_level=140)
    applied = managed("L]ab", desired, confirm=True)
    assert applied["result"] and applied["changes"] == preview["changes"]
    for test in (True, False):
        lab["opts"]["test"] = test
        repeat = managed("L]ab", desired, confirm=True)
        assert repeat["result"] is True and not repeat["changes"]
    assert lab["writes"] == ["ALTER DATABASE [L]]ab] SET COMPATIBILITY_LEVEL = 140"]
    lab["conn"].cursor.return_value.nextset.assert_called_once()


@pytest.mark.parametrize("failure", ["ignored", "replaced", "deferred", "connection"])
def test_uncertain_write(lab, failure):
    if failure == "replaced":
        lab["apply"] = lambda sql: lab["db"].update(compatibility_level=140, created="recreated")
    if failure == "deferred":
        lab["conn"].cursor.return_value.nextset.side_effect = RuntimeError("password-secret")
    if failure == "connection":
        lab["connect"].side_effect = RuntimeError("password-secret")
    result = lab["module"].manage("L]ab", {"compatibility_level": 140}, test=False, confirm=True)
    assert not result["result"] and not result["changes"] and "password-secret" not in str(result)
    assert len(lab["writes"]) == (0 if failure == "connection" else 1)


def test_scoped_plan_and_partial_write(lab):
    desired = {
        "maxdop": 2,
        "legacy_cardinality_estimation": True,
        "parameter_sniffing": False,
        "query_optimizer_hotfixes": True,
    }
    preview = lab["module"].manage("L]ab", desired)
    assert preview["result"] and set(preview["changes"]) == set(desired) and not lab["writes"]

    def apply(sql):
        if "PARAMETER_SNIFFING" in sql:
            raise RuntimeError("credential-secret")
        row = next(item for item in lab["scoped"] if item["name"] in sql)
        row["value"] = 2 if row["name"] == "MAXDOP" else 1

    lab["apply"] = apply
    lab["opts"]["test"] = False
    result = lab["state"].managed("L]ab", desired, confirm=True)
    assert not result["result"] and "credential-secret" not in str(result)
    assert set(result["changes"]) == {"maxdop", "legacy_cardinality_estimation"}
    assert lab["writes"] == [
        "ALTER DATABASE SCOPED CONFIGURATION SET " + s
        for s in ("MAXDOP = 2", "LEGACY_CARDINALITY_ESTIMATION = ON", "PARAMETER_SNIFFING = OFF")
    ]
    assert desired["parameter_sniffing"] is False


@pytest.mark.parametrize(
    "bad",
    [
        {"maxdop": -1},
        {"maxdop": True},
        {"maxdop": 32768},
        {"parameter_sniffing": 1},
        {"parameter_sniffing": "OFF"},
        {"auto_update_statistics": False, "auto_update_statistics_async": True},
        {"page_verify": "NONE"},
        {"auto_create_statistics": 0},
    ],
)
def test_no_partial_plan(lab, bad):
    result = lab["module"].manage(
        "L]ab", {"compatibility_level": 140, **bad}, test=False, confirm=True
    )
    assert not result["result"] and not lab["writes"]


@pytest.mark.parametrize("missing", ["permission", "setting", "unknown"])
def test_scoped_preflight(lab, missing):
    if missing == "permission":
        lab["db"]["can_scope"] = None
    elif missing == "setting":
        lab["scoped"].pop(0)
    else:
        lab["scoped"][0]["value"] = None
    result = lab["module"].manage(
        "L]ab", {"compatibility_level": 140, "maxdop": 2}, test=False, confirm=True
    )
    assert not result["result"] and not lab["writes"]


def test_statistics(lab):
    desired = {"auto_update_statistics_async": True}
    lab["apply"] = lambda sql: lab["db"].update(desired)
    assert lab["module"].manage("L]ab", desired, test=False, confirm=True)["result"]
    assert lab["writes"] == ["ALTER DATABASE [L]]ab] SET AUTO_UPDATE_STATISTICS_ASYNC ON"]
    assert not lab["module"].manage("L]ab", {"auto_update_statistics": False})["result"]
    lab["db"]["is_incremental"] = True
    assert not lab["module"].manage("L]ab", {"auto_create_statistics": False})["result"]


def tracking(period=3, units="DAYS", cleanup=True):
    return {"enabled": True, "retention_period": period, "units": units, "auto_cleanup": cleanup}


def test_tracking_enable_and_extend(lab):
    manage = lab["module"].manage
    desired = {"change_tracking": tracking()}
    preview = manage("L]ab", desired)
    assert preview["result"] and not lab["writes"]
    assert preview["changes"]["change_tracking"]["old"] == {"enabled": False}
    row = {"retention_period": 3, "retention_period_units": 3, "is_auto_cleanup_on": True}
    lab["apply"] = lambda sql: lab["tracking"].append(row)
    assert manage("L]ab", desired, test=False, confirm=True)["changes"] == preview["changes"]
    assert manage("L]ab", desired, test=False, confirm=True) == {"result": True, "changes": {}}
    assert lab["writes"] == [
        "ALTER DATABASE [L]]ab] SET CHANGE_TRACKING = ON (CHANGE_RETENTION = 3 DAYS, AUTO_CLEANUP = ON)"
    ]
    lab["apply"] = lambda sql: row.update(retention_period=75, retention_period_units=2)
    assert manage("L]ab", {"change_tracking": tracking(75, "HOURS")}, test=False, confirm=True)[
        "result"
    ]
    assert (
        lab["writes"][-1]
        == "ALTER DATABASE [L]]ab] SET CHANGE_TRACKING (CHANGE_RETENTION = 75 HOURS, AUTO_CLEANUP = ON)"
    )


@pytest.mark.parametrize(
    "value",
    [
        {"enabled": False},
        tracking(47, "HOURS", False),
        tracking(3),
        tracking(True),
        tracking(0),
        tracking(7, "DAYS) ; DROP"),
        tracking(cleanup=1),
    ],
)
def test_no_tracking_loss(lab, value):
    lab["tracking"] = [
        {"retention_period": 2, "retention_period_units": 3, "is_auto_cleanup_on": False}
    ]
    result = lab["module"].manage(
        "L]ab", {"compatibility_level": 140, "change_tracking": value}, test=False, confirm=True
    )
    assert not result["result"] and not lab["writes"]


def defaults(lab):
    lab["db"].update(fulltext_installed=1, filestream_level=1, can_create_catalog=1)
    for name, kind in (("G]roup", "FG"), ("Fs1", "FD"), ("Fs2", "FD")):
        lab["groups"].append(
            {
                "name": name,
                "type": kind,
                "is_read_only": False,
                "is_default": name == "Fs1",
                "online": 1,
            }
        )
    lab["catalogs"] = [{"name": "Text]1", "is_default": False, "can_alter": 1}]
    return {
        "default_filegroup": "G]roup",
        "default_filestream_filegroup": "Fs2",
        "default_fulltext_catalog": "Text]1",
    }


def test_defaults(lab):
    desired = defaults(lab)
    manage = lab["module"].manage
    preview = manage("L]ab", desired)
    assert preview["result"] and not lab["writes"]
    assert preview["changes"]["default_filegroup"]["old"] == "PRIMARY"
    assert preview["changes"]["default_filestream_filegroup"]["old"] == "Fs1"
    assert preview["changes"]["default_fulltext_catalog"]["old"] is None

    def apply(sql):
        if "FULLTEXT" in sql:
            lab["catalogs"][0]["is_default"] = True
        else:
            start = 2 if "Fs2" in sql else 0
            lab["groups"][start]["is_default"] = False
            lab["groups"][start + 1]["is_default"] = True

    lab["apply"] = apply
    assert manage("L]ab", desired, test=False, confirm=True)["changes"] == preview["changes"]
    assert manage("L]ab", desired, test=False, confirm=True) == {"result": True, "changes": {}}
    assert lab["writes"] == [
        "ALTER DATABASE [L]]ab] MODIFY FILEGROUP [G]]roup] DEFAULT",
        "ALTER DATABASE [L]]ab] MODIFY FILEGROUP [Fs2] DEFAULT",
        "ALTER FULLTEXT CATALOG [Text]]1] AS DEFAULT",
    ]


@pytest.mark.parametrize(
    "bad",
    [
        "fulltext_installed",
        "filestream_level",
        "can_create_catalog",
        "catalog_right",
        "catalog_case",
        "file_offline",
        "file_read_only",
        "wrong_type",
        "missing",
        "unknown",
    ],
)
def test_defaults_prerequisites_before_any_write(lab, bad):
    desired = defaults(lab)
    if bad in lab["db"]:
        lab["db"][bad] = 0
    elif bad == "catalog_right":
        lab["catalogs"][0]["can_alter"] = None
    elif bad == "catalog_case":
        desired["default_fulltext_catalog"] = "text]1"
    elif bad == "file_offline":
        lab["groups"][-1]["online"] = 0
    elif bad == "file_read_only":
        lab["groups"][1]["is_read_only"] = True
    elif bad == "wrong_type":
        desired["default_filegroup"] = "Fs2"
    elif bad == "missing":
        lab["groups"].pop()
    else:
        desired["default_filegroup"] = "unknown_secret"
    result = lab["module"].manage(
        "L]ab", {"compatibility_level": 140, **desired}, test=False, confirm=True
    )
    assert not result["result"] and not lab["writes"] and "unknown_secret" not in str(result)


@pytest.mark.parametrize(
    "bad", [dict(metadata_visible=0), dict(is_distributor=True), dict(ledger=True)]
)
def test_special_database_guards(lab, bad):
    lab["db"].update(bad, version="16.0.1000.6")
    result = lab["module"].manage("L]ab", {"maxdop": 2}, test=False, confirm=True)
    assert result["result"] is False and not lab["writes"]


def test_inventory_visibility(lab):
    lab["db"]["metadata_visible"] = None
    assert not lab["module"].info("L]ab")["result"]
    lab["connect"].side_effect = RuntimeError("credential-secret")
    failure = lab["module"].info("L]ab")
    assert not failure["result"] and "credential-secret" not in str(failure)


def test_statistics_and_optimizer_apply(lab):
    lab["db"].update(auto_update_statistics=False, page_verify="NONE")
    desired = {
        "auto_update_statistics": True,
        "auto_update_statistics_async": True,
        "query_optimizer_hotfixes": True,
        "page_verify": "CHECKSUM",
    }

    def apply(sql):
        if "HOTFIXES" in sql:
            lab["scoped"][2]["value"] = 1
        elif "PAGE_VERIFY" in sql:
            lab["db"]["page_verify"] = "CHECKSUM"
        else:
            lab["db"][sql.split()[-2].lower()] = True

    lab["apply"] = apply
    result = lab["module"].manage("L]ab", desired, test=False, confirm=True)
    assert result["result"] and set(result["changes"]) == set(desired)
    assert lab["writes"] == [
        "ALTER DATABASE [L]]ab] SET PAGE_VERIFY CHECKSUM",
        "ALTER DATABASE [L]]ab] SET AUTO_UPDATE_STATISTICS ON",
        "ALTER DATABASE [L]]ab] SET AUTO_UPDATE_STATISTICS_ASYNC ON",
        "ALTER DATABASE SCOPED CONFIGURATION SET QUERY_OPTIMIZER_HOTFIXES = ON",
    ]


@pytest.mark.parametrize("identifier", [None, "", " Lab", "Lab\n", "x" * 129])
def test_bad_identifier(lab, identifier):
    assert not lab["module"].info(identifier)["result"]
    lab["connect"].assert_not_called()
