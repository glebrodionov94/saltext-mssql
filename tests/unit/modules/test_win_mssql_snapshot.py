"""Local SQL snapshot contracts; no ODBC connection or filesystem changes."""

from unittest.mock import Mock

import pytest


def test_public_contract():
    from saltext.mssql import modules, states
    from importlib.util import find_spec

    for package in (modules, states):
        assert find_spec(f"{package.__name__}.win_mssql_snapshot_mod") is not None
    from saltext.mssql.modules import win_mssql_snapshot_mod as api
    from saltext.mssql.states import win_mssql_snapshot_mod as state

    for fn in (api.info, api.create, api.isolation):
        assert "CLI Example:" in fn.__doc__
        assert f"win_mssql_snapshot.{fn.__name__} " in fn.__doc__
    for fn in (state.present, state.isolation):
        assert f"win_mssql_snapshot.{fn.__name__}:" in fn.__doc__


@pytest.fixture
def lab(monkeypatch):
    from saltext.mssql.modules import win_mssql_snapshot_mod as api
    from saltext.mssql.states import win_mssql_snapshot_mod as state

    conn = Mock(autocommit=True)
    cursor = conn.cursor.return_value
    cursor.nextset.return_value = False
    source = dict(name="Lab", database_id=7, source_database_id=None, state_desc="ONLINE",
                  create_date="2025-01-01", is_read_only=False, replica_id=None, user_access=0,
                  snapshot_isolation_state=0, is_read_committed_snapshot_on=False,
                  active_transactions=0, major=15, engine=3, is_admin=1)
    files = [dict(name="Data", file_id=1, type_desc="ROWS", physical_name=r"D:\Lab.mdf",
                  state_desc="ONLINE", is_sparse=False),
             dict(name="Log", file_id=2, type_desc="LOG", physical_name=r"D:\Lab.ldf",
                  state_desc="ONLINE", is_sparse=False)]
    dbs = [source]
    catalog = {7: files}

    def query(connection, sql, params):
        assert connection is conn
        if "sys.databases" in sql:
            assert params[0] == "Lab"
            return {"rows": [r.copy() for r in dbs]}
        assert "sys.master_files" in sql
        return {"rows": [r.copy() for r in catalog[params[0]]]}

    monkeypatch.setattr(api, "connect", Mock(return_value=conn))
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    opts = {"test": True}
    monkeypatch.setattr(state, "__opts__", opts, raising=False)
    monkeypatch.setattr(state, "__salt__", {"win_mssql_snapshot.create": api.create,
                                          "win_mssql_snapshot.isolation": api.isolation}, raising=False)
    from saltext.mssql.utils import _sql

    monkeypatch.setattr(_sql, "execute_query", query)
    from types import SimpleNamespace

    return SimpleNamespace(**locals())


def test_inventory(lab):
    result = lab.api.info("Lab", instance_name="LAB01")
    assert result["result"] and result["database"] == lab.source
    assert result["files"] == lab.files and result["snapshots"] == []
    lab.api.connect.assert_called_once_with("LAB01", {}, 15, "master")
    lab.cursor.execute.assert_not_called()
    lab.conn.close.assert_called_once()


@pytest.mark.parametrize("enabled", [True, False])
def test_isolation_cycle(lab, enabled):
    lab.source["snapshot_isolation_state"] = int(not enabled)
    expected = {"allow_snapshot_isolation": {"old": not enabled, "new": enabled}}
    preview = lab.state.isolation("Lab", enabled)
    assert preview["result"] is None and preview["changes"] == expected
    lab.cursor.execute.assert_not_called()
    lab.opts["test"] = False
    lab.cursor.execute.side_effect = lambda sql: lab.source.update(snapshot_isolation_state=int(enabled))
    applied = lab.state.isolation("Lab", enabled)
    assert applied["result"] and applied["changes"] == expected
    assert lab.state.isolation("Lab", enabled)["changes"] == {}
    lab.opts["test"] = True
    assert lab.state.isolation("Lab", enabled)["result"] is True
    lab.cursor.execute.assert_called_once()
    sql = lab.cursor.execute.call_args.args[0]
    assert "ALTER DATABASE [Lab] SET ALLOW_SNAPSHOT_ISOLATION " + ("ON" if enabled else "OFF") in sql
    assert "READ_COMMITTED_SNAPSHOT" not in sql and "ROLLBACK" not in sql
    lab.cursor.nextset.assert_called_once()


@pytest.mark.parametrize("kwargs", [{"test": 0}, {"test": "True"}, {"test": False},
                                    {"test": False, "confirm": 1}, {"confirm": "true"}])
def test_no_implicit_consent(lab, kwargs):
    assert not lab.api.isolation("Lab", True, **kwargs)["result"]
    lab.api.connect.assert_not_called()


def test_verify_isolation(lab):
    lab.opts["test"] = False
    failed = lab.state.isolation("Lab", True)
    assert not failed["result"] and "readback" in failed["comment"].lower()
    lab.cursor.execute.assert_called_once()


@pytest.mark.parametrize("patch", [dict(database_id=4), dict(state_desc="OFFLINE"),
    dict(is_read_only=True), dict(user_access=1), dict(replica_id="ag"), dict(source_database_id=6),
    dict(snapshot_isolation_state=2), dict(snapshot_isolation_state=3), dict(active_transactions=1),
    dict(major=13), dict(engine=5), dict(is_admin=0), dict(name="LAB")])
def test_unsafe_database(lab, patch):
    lab.source.update(patch)
    lab.catalog[lab.source["database_id"]] = lab.files
    report = lab.api.isolation("Lab", True, test=False, confirm=True)
    assert report["result"] is False and not report["changes"]
    lab.cursor.execute.assert_not_called()


@pytest.mark.parametrize("enabled", [1, "off", None])
def test_require_literal_bool(lab, enabled):
    assert not lab.api.isolation("Lab", enabled)["result"]
    lab.api.connect.assert_not_called()


def test_active_transaction_noop_and_write_guard(lab):
    lab.source["active_transactions"] = 1
    assert lab.api.isolation("Lab", False)["result"]
    lab.source["active_transactions"] = 0
    lab.api.isolation("Lab", True, test=False, confirm=True)
    sql = lab.cursor.execute.call_args.args[0]
    assert "@@TRANCOUNT" in sql and "sys.dm_tran_session_transactions" in sql
    assert "database_id" in sql and "create_date" in sql


DEST = {"Data": "D:/SQL/Point.ss"}


def install_snapshot(lab):
    lab.dbs.append(dict(lab.source, name="Point", database_id=8, source_database_id=7,
                        is_read_only=True))
    lab.catalog[8] = [dict(lab.files[0], physical_name=r"D:\SQL\Point.ss", is_sparse=True)]


def test_create_cycle(lab, monkeypatch):
    from saltext.mssql.utils import _snapshot

    check = Mock()
    monkeypatch.setattr(_snapshot, "check_path", check, raising=False)
    lab.files.append(dict(lab.files[0], file_id=3, name="D'ata]", physical_name=r"D:\Lab.ndf"))
    files = {**DEST, "D'ata]": "D:/SQL/Next.ss"}
    preview = lab.state.present("Point", "Lab", files)
    assert preview["result"] is None, preview
    assert preview["changes"] == {"created": {"name": "Point", "source": "Lab",
        "files": {"Data": r"D:\SQL\Point.ss", "D'ata]": r"D:\SQL\Next.ss"}}}
    assert check.call_count == 2
    lab.cursor.execute.assert_not_called()

    def create(sql):
        install_snapshot(lab)
        lab.catalog[8].append(dict(lab.files[2], physical_name=r"D:\SQL\Next.ss", is_sparse=True))

    lab.cursor.execute.side_effect = create
    lab.opts["test"] = False
    applied = lab.state.present("Point", "Lab", files)
    assert applied["result"] and applied["changes"] == preview["changes"], applied
    repeat = lab.state.present("Point", "Lab", files)
    assert repeat["result"] and not repeat["changes"]
    assert check.call_count == 4
    lab.cursor.execute.assert_called_once()
    sql = lab.cursor.execute.call_args.args[0]
    assert "CREATE DATABASE [Point] ON" in sql and " AS SNAPSHOT OF [Lab]" in sql
    assert "D" + "'" * 4 + "ata]" in sql and sql.count("FILENAME") == 2
    assert all(term not in sql for term in ("Log", "DROP", "RESTORE", "ALTER DATABASE"))
    assert files["Data"] == "D:/SQL/Point.ss"
    assert lab.api.info("Lab")["snapshots"][0]["files"] == lab.catalog[8]


def test_reject_ordinary_database_and_other_source(lab):
    install_snapshot(lab)
    for value in (None, 42):
        lab.dbs[1]["source_database_id"] = value
        result = lab.api.create("Point", "Lab", DEST, test=False, confirm=True)
        assert not result["result"] and "replacement" in result["error"]
    lab.cursor.execute.assert_not_called()


@pytest.mark.parametrize("files", [None, {}, {"Log": "D:/SQL/Point.ss"}, {**DEST, "Log": "D:/X.ss"},
    {"Data": "../x.ss"}, {"Data": "//server/share/x.ss"}, {"Data": "D:/dir/../x.ss"},
    {"Data": "D:/NUL.ss"}, {"Data": "D:/x.mdf"}, {"Data": "D:/a:x.ss"}])
def test_invalid_sparse_plan(lab, files):
    report = lab.api.create("Point", "Lab", files)
    assert not report["result"] and "file" in report["error"].lower()
    lab.cursor.execute.assert_not_called()


@pytest.mark.parametrize("kind", ["engine", "sparse", "offline", "filestream", "duplicate", "busy"])
def test_unsupported_snapshot(lab, monkeypatch, kind):
    from saltext.mssql.utils import _snapshot

    monkeypatch.setattr(_snapshot, "check_path", Mock(), raising=False)
    files = DEST.copy()
    if kind == "engine":
        lab.source["engine"] = 4
    elif kind == "sparse":
        lab.files[0]["is_sparse"] = True
    elif kind == "offline":
        lab.files[0]["state_desc"] = "OFFLINE"
    elif kind == "filestream":
        lab.files.append(dict(lab.files[0], type_desc="FILESTREAM", file_id=3, name="fs"))
    elif kind == "duplicate":
        files["Extra"] = "D:/sql/point.ss"
        lab.files.append(dict(lab.files[0], name="Extra", file_id=3))
    else:
        lab.source["active_transactions"] = 2
    report = lab.api.create("Point", "Lab", files, test=False, confirm=True)
    assert not report["result"]
    lab.cursor.execute.assert_not_called()


@pytest.mark.parametrize("drift", ["physical_name", "is_sparse", "state_desc", "name", "source"])
def test_no_replacement(lab, drift):
    install_snapshot(lab)
    if drift == "source":
        lab.dbs[1]["name"] = "POINT"
    else:
        lab.catalog[8][0][drift] = False if drift == "is_sparse" else "unexpected"
    report = lab.api.create("Point", "Lab", DEST, test=False, confirm=True)
    assert not report["result"] and "snapshot" in report["error"].lower()
    lab.cursor.execute.assert_not_called()


@pytest.mark.parametrize("mode", ["missing", "identity", "deferred"])
def test_uncertain_write_not_replayed(lab, monkeypatch, mode, caplog):
    from saltext.mssql.utils import _snapshot

    monkeypatch.setattr(_snapshot, "check_path", Mock())
    if mode == "deferred":
        lab.cursor.nextset.side_effect = [True, RuntimeError("Private-ODBC-Secret")]
    elif mode == "identity":
        def swap(sql):
            install_snapshot(lab)
            lab.source["create_date"] = "2026-01-01"

        lab.cursor.execute.side_effect = swap
    report = lab.api.create("Point", "Lab", DEST, test=False, confirm=True)
    assert report["result"] is False and not report["changes"]
    assert "Private-ODBC-Secret" not in str(report) + caplog.text
    lab.cursor.execute.assert_called_once()
    lab.conn.close.assert_called_once()


def test_standard_snapshot_preview(lab, monkeypatch):
    from saltext.mssql.utils import _snapshot

    lab.source["engine"] = 2
    monkeypatch.setattr(_snapshot, "check_path", Mock())
    assert lab.api.create("Point", "Lab", DEST)["result"]
    lab.cursor.execute.assert_not_called()


def test_wrong_file_identity(lab):
    install_snapshot(lab)
    lab.catalog[8][0]["file_id"] = 3
    assert not lab.api.create("Point", "Lab", DEST)["result"]


def test_require_autocommit(lab):
    lab.conn.autocommit = False
    assert not lab.api.isolation("Lab", True, test=False, confirm=True)["result"]
    lab.cursor.execute.assert_not_called()


def test_occupied_path(lab, monkeypatch):
    from saltext.mssql.utils import _snapshot

    check = Mock(side_effect=_snapshot.Refusal("File path is already occupied"))
    monkeypatch.setattr(_snapshot, "check_destination", check)
    failed = lab.api.create("Point", "Lab", DEST, test=False, confirm=True)
    assert not failed["result"] and "occupied" in failed["error"]
    check.assert_called_once_with(r"D:\SQL\Point.ss")
    lab.cursor.execute.assert_not_called()


def test_loader_and_access_failure(lab, monkeypatch):
    monkeypatch.setattr(lab.api, "is_windows", lambda: True)
    assert lab.api.__virtual__() == lab.state.__virtual__() == "win_mssql_snapshot"
    monkeypatch.setattr(lab.api, "is_windows", lambda: False)
    assert lab.api.__virtual__()[0] is False
    lab.api.connect.side_effect = RuntimeError("Private-ODBC-Secret")
    failed = lab.state.present("Point", "Lab", DEST)
    assert not failed["result"] and "Private-ODBC-Secret" not in str(failed)
    lab.cursor.execute.assert_not_called()


@pytest.mark.parametrize("name", ["lab", "Lab", "", "bad\0name", "a" * 129])
def test_invalid_target_before_connect(lab, name):
    report = lab.api.create(name, "Lab", DEST, test=False, confirm=True)
    assert report["result"] is False
    lab.api.connect.assert_not_called()


def test_no_write_without_create_consent(lab):
    assert not lab.api.create("Point", "Lab", DEST, test=False)["result"]
    lab.api.connect.assert_not_called()


def test_non_sparse_volume(lab, monkeypatch):
    from saltext.mssql.utils import _snapshot

    monkeypatch.setattr(_snapshot, "check_destination", Mock())
    monkeypatch.setattr(_snapshot, "os", Mock(name="platform"))
    _snapshot.os.name = "nt"
    monkeypatch.setattr(_snapshot.ctypes, "windll", Mock(), raising=False)
    failed = lab.api.create("Point", "Lab", DEST, test=False, confirm=True)
    assert failed["result"] is False and "NTFS" in failed["error"]
    lab.cursor.execute.assert_not_called()
