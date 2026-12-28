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

    monkeypatch.setenv("COMPUTERNAME", "SQLHOST")
    conn = MagicMock()
    conn.cursor.return_value.nextset.return_value = False
    data = {
        "db": {
            "name": "L]ab",
            "database_id": 9,
            "host": "sqlhost",
            "instance": "MSSQLSERVER",
            "created": "2026-01-02T01:02:03.123000",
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
            "auto_close": False,
            "auto_shrink": False,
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
                "data_space_id": 1,
                "type": "FG",
                "is_default": True,
                "is_read_only": False,
                "online": 1,
            }
        ],
        "catalogs": [],
        "tracking": [],
        "writes": [],
        "checks": [],
        "guard": [{"ready": 1}],
        "opts": {"test": True},
        "module": module,
        "state": state,
        "conn": conn,
    }

    def query(connection, sql, params=()):
        assert connection is conn and sql.count("?") == len(params)
        if "sys.dm_exec_sessions" in sql:
            data["checks"].append((sql, params))
            if "on_check" in data:
                data["on_check"]()
            rows = data["guard"]
        elif "is_ledger_on" in sql:
            assert int(data["db"]["version"].split(".")[0]) >= 16
            rows = [{"ledger": data["db"]["ledger"]}]
        elif "sys.databases" in sql:
            assert params == ("L]ab",) and "DB_ID()" in sql
            assert "is_auto_shrink_on AS auto_shrink" in sql
            assert "is_auto_close_on AS auto_close" in sql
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

    def write(batch, params):
        assert params == data["checks"][0][1]
        sql = batch.split("END;\n", 1)[1]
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
    lab["db"].update(version=f"{major}.0.2000.5", compatibility_level=major * 10, instance="dev")
    result = lab["module"].info("L]ab", instance_name="DEV")
    assert result["result"] is True
    assert result["item"]["state"]["compatibility_levels"] == list(range(100, major * 10 + 1, 10))
    assert result["item"]["state"]["properties"]["compatibility_level"] == major * 10
    assert result["item"]["state"]["properties"]["snapshot_isolation"] == "OFF"
    assert result["item"]["state"]["properties"]["ledger"] is (False if major >= 16 else None)
    assert result["item"]["state"]["database"]["version"] == lab["db"]["version"]
    assert result["item"]["state"]["database"]["created"] == "2026-01-02T01:02:03.123000"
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
        lab["apply"] = lambda sql: lab["db"].update(
            compatibility_level=140, created="2026-01-02T01:02:03.127000"
        )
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
    assert preview["result"] and set(preview["plan"]) == set(desired) and not lab["writes"]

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


@pytest.mark.parametrize("key", ["auto_shrink", "auto_close"])
def test_disable_automatic_option(lab, key):
    lab["db"].update(auto_shrink=True, auto_close=True)
    assert lab["module"].info("L]ab")["item"]["state"]["properties"][key] is True
    manage = lab["state"].managed
    desired = {key: False}
    diff = {key: {"old": True, "new": False}}
    preview = manage("L]ab", desired)
    assert preview["result"] is None and preview["changes"] == diff
    lab["opts"]["test"] = False
    assert manage("L]ab", desired)["result"] is False
    assert not lab["writes"]
    lab["apply"] = lambda sql: lab["db"].update({key: False})
    applied = manage("L]ab", desired, confirm=True)
    assert applied["result"] is True and applied["changes"] == diff
    repeat = manage("L]ab", desired, confirm=True)
    assert repeat["result"] is True and not repeat["changes"]
    assert lab["writes"] == [f"ALTER DATABASE [L]]ab] SET {key.upper()} OFF"]


@pytest.mark.parametrize("key", ["auto_shrink", "auto_close"])
@pytest.mark.parametrize("value", [True, 0, "OFF", None])
def test_off_only_preflight(lab, key, value):
    desired = {"compatibility_level": 140, key: value}
    result = lab["module"].manage("L]ab", desired, test=False, confirm=True)
    assert result["result"] is False and not result["changes"] and not lab["writes"]


@pytest.mark.parametrize("invalid", [None, "0", 2, 0.0])
def test_unverified_automatic_option(lab, invalid):
    lab["db"].update(auto_shrink=True, auto_close=invalid)
    desired = {"auto_shrink": False, "auto_close": False}
    result = lab["module"].manage("L]ab", desired, test=False, confirm=True)
    assert result["result"] is False and not lab["writes"]


def test_automatic_option_readback_failure(lab):
    lab["db"].update(auto_shrink=True, auto_close=True)
    lab["apply"] = lambda sql: lab["db"].update(auto_shrink=False)
    desired = {"auto_shrink": False, "auto_close": False}
    result = lab["module"].manage("L]ab", desired, test=False, confirm=True)
    assert result["result"] is False and "Readback mismatch" in result["error"]["message"]
    assert result["changes"] == {"auto_shrink": {"old": True, "new": False}}
    assert lab["writes"] == [
        "ALTER DATABASE [L]]ab] SET AUTO_SHRINK OFF",
        "ALTER DATABASE [L]]ab] SET AUTO_CLOSE OFF",
    ]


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
    assert preview["plan"]["change_tracking"]["old"] == {"enabled": False}
    row = {"retention_period": 3, "retention_period_units": 3, "is_auto_cleanup_on": True}
    lab["apply"] = lambda sql: lab["tracking"].append(row)
    assert manage("L]ab", desired, test=False, confirm=True)["changes"] == preview["plan"]
    assert manage("L]ab", desired, test=False, confirm=True) == {
        "result": True, "changes": {}, "mode": "apply", "phase": "noop", "uncertain": False,
        "status": "noop", "comment": "Database options already match",
    }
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
                "data_space_id": len(lab["groups"]) + 1,
                "type": kind,
                "is_read_only": False,
                "is_default": name == "Fs1",
                "online": 1,
            }
        )
    lab["catalogs"] = [
        {"name": "Text]1", "fulltext_catalog_id": 5, "is_default": False, "can_alter": 1}
    ]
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
    assert preview["plan"]["default_filegroup"]["old"] == "PRIMARY"
    assert preview["plan"]["default_filestream_filegroup"]["old"] == "Fs1"
    assert preview["plan"]["default_fulltext_catalog"]["old"] is None

    def apply(sql):
        if "FULLTEXT" in sql:
            lab["catalogs"][0]["is_default"] = True
        else:
            start = 2 if "Fs2" in sql else 0
            lab["groups"][start]["is_default"] = False
            lab["groups"][start + 1]["is_default"] = True

    lab["apply"] = apply
    assert manage("L]ab", desired, test=False, confirm=True)["changes"] == preview["plan"]
    assert manage("L]ab", desired, test=False, confirm=True) == {
        "result": True, "changes": {}, "mode": "apply", "phase": "noop", "uncertain": False,
        "status": "noop", "comment": "Database options already match",
    }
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


@pytest.mark.parametrize(
    "metadata",
    [
        {"host": "OTHER"},
        {"instance": "OTHER"},
        {"host": None},
        {"database_id": 9.5},
        {"database_id": 32767},
        {"created": "not a date"},
        {"created": "2026-01-02T01:02:03.123456"},
    ],
)
def test_refuse_unverified_identity(lab, metadata):
    lab["db"].update(metadata)
    for preview in (True, False):
        result = lab["module"].manage("L]ab", {"maxdop": 2}, test=preview, confirm=True)
        assert result["result"] is False and not result["changes"]
    assert not lab["writes"]


@pytest.mark.parametrize(
    "guard", [[], [{"ready": None}], [{"ready": 0}], [{"ready": 1.0}], [{"ready": 1}] * 2]
)
def test_active_or_unobservable_database(lab, guard):
    lab["guard"] = guard
    for preview in (True, False):
        lab["opts"]["test"] = preview
        result = lab["state"].managed("L]ab", {"maxdop": 2}, confirm=True)
        assert result["result"] is False and result["changes"] == {}
        assert not lab["writes"]
        assert lab["state"].managed("L]ab", {"maxdop": 0}, confirm=True)["result"] is True
    assert len(lab["checks"]) == 2


def test_activity_and_identity_checked_in_alter_batch(lab):
    lab["apply"] = lambda sql: lab["scoped"][0].update(value=2)
    result = lab["module"].manage("L]ab", {"maxdop": 2}, test=False, confirm=True)
    assert result["result"] and len(lab["writes"]) == 1
    check, params = lab["checks"][0]
    assert params == ("L]ab", 9, "2026-01-02 01:02:03.123")
    assert "DB_ID()" in check and "CONVERT(varbinary" in check
    assert "VIEW SERVER PERFORMANCE STATE" in check and "VIEW SERVER STATE" in check
    assert "sys.dm_exec_requests" in check and "sys.dm_tran_locks" in check
    assert check.count("<> @@SPID") == 3
    batch, bound = lab["conn"].cursor.return_value.execute.call_args.args
    assert bound == params and check in batch
    assert batch.index("IF NOT EXISTS") < batch.index("THROW") < batch.index("ALTER DATABASE")
    assert "ROLLBACK" not in batch and "KILL" not in batch


@pytest.mark.parametrize("drift", ["changed", "missing", "converged"])
def test_keep_only_verified_step_on_pending_drift(lab, drift):
    def apply(sql):
        lab["db"]["compatibility_level"] = 140
        if drift == "missing":
            lab["scoped"].pop(0)
        else:
            lab["scoped"][0]["value"] = 2 if drift == "converged" else 3

    lab["apply"] = apply
    lab["opts"]["test"] = False
    result = lab["state"].managed("L]ab", {"compatibility_level": 140, "maxdop": 2}, confirm=True)
    assert result["result"] is False
    assert result["changes"] == {"compatibility_level": {"old": 150, "new": 140}}
    assert lab["writes"] == ["ALTER DATABASE [L]]ab] SET COMPATIBILITY_LEVEL = 140"]


@pytest.mark.parametrize(
    "response",
    [
        None,
        {},
        {"result": "False", "changes": {"maxdop": {}}},
        {"result": True, "changes": []},
        {"result": True, "changes": {"maxdop": {}}},
        {"result": True, "changes": {"maxdop": {"old": 0, "new": 3}}},
        {"result": True, "changes": {}, "error": "blocked"},
        {"result": False, "changes": {}},
        {"result": False, "changes": {"maxdop": {"old": 0, "new": 2}}, "error": "blocked"},
        RuntimeError("credential-secret"),
    ],
)
def test_state_preview_fails_closed(lab, response):
    call = MagicMock(return_value=response)
    if isinstance(response, Exception):
        call.side_effect = response
    lab["state"].__salt__["win_mssql_database_options.manage"] = call
    result = lab["state"].managed("L]ab", {"maxdop": 2}, confirm=True)
    assert result["result"] is False and result["changes"] == {}
    assert "credential-secret" not in str(result) and "already match" not in result["comment"]
    assert call.call_args.kwargs["test"] is True
    assert call.call_args.kwargs["confirm"] is False


@pytest.mark.parametrize("test,confirm", [(None, True), (False, 1), (False, False), (True, 1)])
def test_state_invalid_consent_never_dispatches(lab, test, confirm):
    call = MagicMock(return_value={"result": True, "changes": {}})
    lab["state"].__salt__["win_mssql_database_options.manage"] = call
    lab["opts"]["test"] = test
    result = lab["state"].managed("L]ab", {"maxdop": 2}, confirm=confirm)
    assert result["result"] is False and not result["changes"]
    call.assert_not_called()


@pytest.mark.parametrize("drift", ["identity", "retention"])
def test_revalidate_after_activity_probe_before_first_write(lab, drift):
    row = {"retention_period": 2, "retention_period_units": 3, "is_auto_cleanup_on": True}
    lab["tracking"] = [row]
    if drift == "identity":
        lab["on_check"] = lambda: lab["db"].update(database_id=10)
    else:
        lab["on_check"] = lambda: row.update(retention_period=7)
    result = lab["module"].manage(
        "L]ab", {"change_tracking": tracking(3)}, test=False, confirm=True
    )
    assert result["result"] is False and not result["changes"]
    assert not lab["writes"]


def test_activity_between_steps_stops_after_verified_progress(lab):
    def apply(sql):
        lab["db"]["compatibility_level"] = 140
        lab["guard"] = []

    lab["apply"] = apply
    result = lab["module"].manage(
        "L]ab", {"compatibility_level": 140, "maxdop": 2}, test=False, confirm=True
    )
    assert result["result"] is False and result["status"] == "partial"
    assert result["error"]["stage"] == "recheck"
    assert result["changes"] == {"compatibility_level": {"old": 150, "new": 140}}
    assert len(lab["writes"]) == 1


@pytest.mark.parametrize("key", ["default_filegroup", "default_fulltext_catalog"])
@pytest.mark.parametrize("when", ["before", "after"])
def test_replaced_default_target_is_not_verified(lab, key, when):
    desired = {key: defaults(lab)[key]}
    if key == "default_filegroup":
        target, field = lab["groups"][1], "data_space_id"
    else:
        target, field = lab["catalogs"][0], "fulltext_catalog_id"

    def replace():
        target[field] += 10

    def apply(sql):
        if when == "after":
            replace()
        if key == "default_filegroup":
            lab["groups"][0]["is_default"] = False
        target["is_default"] = True

    if when == "before":
        lab["on_check"] = replace
    lab["apply"] = apply
    result = lab["module"].manage("L]ab", desired, test=False, confirm=True)
    assert result["result"] is False and not result["changes"]
    assert len(lab["writes"]) == (0 if when == "before" else 1)


def test_options_reusable_subset(lab):
    lab["db"].update(auto_close=True, page_verify="NONE")
    api = lab["module"]
    result = api.info("L]ab")
    args = result["item"]["settings"]
    assert args["maxdop"] == 0
    for key in ("auto_close", "page_verify", "ledger", "change_tracking", "snapshot_isolation"):
        assert key in result["item"]["metadata"]["omitted"] and key not in args
    preview = api.manage("L]ab", settings=args, test=True)
    assert preview["result"] is True and not preview["changes"] and not lab["writes"]


def test_options_unconfirmed_readback(lab):
    reply = lab["module"].manage("L]ab", {"maxdop": 2}, test=False, confirm=True)
    assert reply["result"] is False and reply["phase"] == "verify" and reply["uncertain"]
    assert len(lab["writes"]) == 1 and not reply["changes"]


def test_options_provider_message(lab):
    lab["state"].__salt__["win_mssql_database_options.manage"] = MagicMock(
        return_value={"result": False, "error": "credential-secret", "changes": {}})
    assert "credential-secret" not in str(lab["state"].managed("L]ab", {"maxdop": 2}))
