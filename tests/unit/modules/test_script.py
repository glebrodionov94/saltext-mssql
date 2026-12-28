"""Bounded script contracts; never contact SQL Server."""

import hashlib
import os
from importlib import import_module
from importlib.util import find_spec
from unittest.mock import Mock, call

import pytest

MODULE = "saltext.mssql.modules.win_mssql_script_mod"
READ = "SELECT COUNT(*) AS value FROM dbo.Markers WHERE id = ?"
WRITE = "INSERT INTO dbo.Markers (id) VALUES (?)"
TARGET = dict(instance_name="MSSQLSERVER", database="Reports", timeout=5, statement_timeout=30)


def row(value):
    return {"result": True, "columns": ["value"], "rows": [{"value": value}]}


@pytest.fixture
def api(monkeypatch):
    module = import_module(MODULE)
    sql = Mock()
    sql.server_info.return_value = {
        "result": True, "server": {"product_version": "15.0.2000.5", "engine_edition": 2}
    }
    sql.query.return_value = row(1)
    sql.execute.return_value = {"result": True, "rowcount": 1}
    monkeypatch.setattr(module, "__salt__", {
        "win_mssql.query": sql.query, "win_mssql.execute": sql.execute,
        "win_mssql.server_info": sql.server_info,
    }, raising=False)
    monkeypatch.setattr(module, "__pillar__", {}, raising=False)
    conn = sql.connect.return_value
    conn.autocommit = True
    cursor = conn.cursor.return_value
    cursor.nextset.return_value = False
    cursor.fetchmany.side_effect = [[(0,)], [(1,)], [(1,)]]

    def record(statement, params=()):
        if statement.lstrip().lower().startswith(("insert", "update")):
            report = sql.execute(statement=statement, parameters=params, confirm=True, **TARGET)
            if not report["result"]:
                raise RuntimeError(report["error"])
            cursor.rowcount = report["rowcount"]

    cursor.execute.side_effect = record
    monkeypatch.setattr(module._script, "connect", sql.connect, raising=False)
    return module, sql


def test_loader_contract(monkeypatch):
    assert find_spec(MODULE) is not None, "Missing win_mssql_script execution module"
    module = import_module(MODULE)
    monkeypatch.setattr(module, "_is_windows", lambda: True)
    assert module.__virtual__() == "win_mssql_script"
    monkeypatch.setattr(module, "_is_windows", lambda: False)
    assert module.__virtual__()[0] is False


def test_count_and_check(api):
    module, sql = api
    sql.query.side_effect = [row(3), row(0), row(1)]
    assert module.get("Reports", READ, [7]) == {"result": True, "value": 3}
    assert module.test("Reports", READ, [7]) == {"result": True, "compliant": False}
    assert module.test("Reports", READ, [7]) == {"result": True, "compliant": True}
    assert sql.query.call_args_list == [call(statement=READ, parameters=(7,), **TARGET)] * 3
    sql.execute.assert_not_called()


@pytest.mark.parametrize("options", [
    {"database": "master"}, {"instance_name": "other\\node"}, {"database": ""},
    {"timeout": False}, {"statement_timeout": 0}, {"timeout": 86401},
    {"test_sql": READ + "; DROP TABLE dbo.Markers"}, {"test_sql": "SELECT * FROM dbo.Markers"},
    {"test_sql": READ.replace("dbo", "external.dbo")}, {"test_sql": "x" * 65537},
    {"parameters": []}, {"parameters": [None]}, {"parameters": "7"},
    {"parameters": [7] * 33}, {"parameters": ["x" * 4001]}, {"parameters": [2**63]},
    {"parameters": ["a\x00b"]}, {"parameters": [{}]}, {"parameters": [1.5]},
])
def test_invalid_probe_never_connects(api, options):
    module, sql = api
    args = {"database": "Reports", "test_sql": READ, "parameters": [7], **options}
    report = module.test(**args)
    assert report["result"] is False and report["error_type"] == "InvalidInput"
    assert not sql.mock_calls


@pytest.mark.parametrize("server", [{}, {"product_version": "13.0.1", "engine_edition": 3},
                                      {"product_version": "16.0.1", "engine_edition": 5}])
def test_unsupported_engine(api, server):
    module, sql = api
    sql.server_info.return_value["server"] = server
    assert module.test("Reports", READ, [7])["result"] is False
    sql.query.assert_not_called()
    sql.execute.assert_not_called()


@pytest.mark.parametrize("report", [row(2), row(None), row("1"), row(True), row(-1),
                                    dict(row(0), rows=[]), dict(row(0), rows=[{}, {}]),
                                    {"result": False, "error": "sentinel"}])
def test_bad_probe_is_not_drift(api, report):
    module, sql = api
    sql.query.return_value = report
    result = module.test("Reports", READ, [7])
    assert result["result"] is False and "sentinel" not in str(result)
    sql.execute.assert_not_called()


OPTIONS = dict(database="Reports", test_sql=READ, set_sql=WRITE, test_parameters=[7],
               set_parameters=[7])


def test_preview_write_verify_repeat(api):
    module, sql = api
    sql.query.side_effect = [row(0), row(0), row(1), row(1)]
    preview = module.apply(**OPTIONS)
    assert preview["result"] is True and preview["status"] == "planned" and preview["phase"] == "preview"
    assert preview["changes"] == {} and preview["plan"] == {"compliant": {"old": False, "new": True}}
    sql.execute.assert_not_called()
    result = module.apply(**OPTIONS, test=False, confirm=True)
    assert result["result"] is True and result["status"] == "applied" and result["phase"] == "verify"
    assert result["changes"] == preview["plan"]
    repeat = module.apply(**OPTIONS, test=False, confirm=True)
    assert repeat["result"] is True and repeat["status"] == "noop" and repeat["phase"] == "read"
    assert not repeat["changes"]
    sql.execute.assert_called_once_with(statement=WRITE, parameters=(7,), confirm=True, **TARGET)
    assert sql.query.call_args_list == [call(statement=READ, parameters=(7,), **TARGET)] * 4


@pytest.mark.parametrize("options", [
    {"confirm": "True"}, {"confirm": 1}, {"confirm": False}, {"confirm": None},
    {"test": 0}, {"test": None}, {"test": "False"}, {"set_parameters": []},
    {"set_sql": WRITE + "; EXEC master..xp_cmdshell ?", "set_parameters": [7, "sentinel"]},
    {"set_sql": WRITE.replace("dbo", "other")}, {"set_sql": WRITE.replace("id", "other")},
    {"set_sql": WRITE.replace("?", "$(id)"), "set_parameters": []},
    {"set_sql": WRITE.replace("id", "id, name")}, {"set_parameters": [8]},
    {"set_sql": "UPDATE dbo.Markers SET id = ?"}, {"set_sql": "DELETE FROM dbo.Markers WHERE id = ?"},
    {"set_sql": "!! dir"}, {"set_sql": ":r local.sql"}, {"set_sql": WRITE + "\nGO"},
    {"test_sql": READ.split(" WHERE")[0], "test_parameters": []},
])
def test_rejected_before_probe(api, options):
    module, sql = api
    report = module.apply(**{**OPTIONS, "test": False, "confirm": True, **options})
    assert report["result"] is False and "sentinel" not in str(report)
    assert not sql.mock_calls


@pytest.mark.parametrize("outcome", ["denied", "uncertain", "missing", "unreadable", "drift"])
def test_no_replay_or_leaks(api, caplog, outcome):
    module, sql = api
    sql.query.side_effect = [row(0), row(1)]
    if outcome == "denied":
        sql.execute.return_value = {"result": False, "error": "sentinel"}
    elif outcome == "uncertain":
        sql.execute.side_effect = RuntimeError("sentinel")
    elif outcome == "unreadable":
        sql.query.side_effect = [row(0), RuntimeError("sentinel")]
    elif outcome == "missing":
        sql.query.side_effect = [row(0), row(0)]
    else:
        sql.query.side_effect = [row(2)]
    result = module.apply(**OPTIONS, test=False, confirm=True)
    assert result["result"] is False
    assert "sentinel" not in str(result) + caplog.text
    assert sql.execute.call_count == (0 if outcome == "drift" else 1)
    verified = outcome in ("unreadable", "missing")
    assert sql.query.call_count == (2 if verified else 1)
    if verified:
        assert result["set_executed"] is True and result["status"] == "uncertain" and not result["changes"]


@pytest.mark.parametrize("count", [0, 2, None])
@pytest.mark.parametrize("preview", [True, False])
def test_update_requires_one_existing_key_before_plan_or_write(api, count, preview):
    module, sql = api
    probe = READ.replace("WHERE", "WHERE label = ? AND")
    update = "  uPdAtE TOP (1) dbo.Markers SET label = ? WHERE id = ?;"
    sql.query.side_effect = [row(0), row(count)]
    result = module.apply("Reports", probe, update, ["ok", 7], ["ok", 7],
                          test=preview, confirm=True)
    sql.execute.assert_not_called()
    assert result["result"] is False and result["error"]["code"] == "ReadError"
    assert sql.query.call_args_list == [
        call(statement=probe, parameters=("ok", 7), **TARGET),
        call(statement=READ, parameters=(7,), **TARGET),
    ]


def test_bound_update_has_a_one_row_limit(api, caplog):
    module, sql = api
    data = ["sentinel'; DROP TABLE Reports; --", 7]
    update = "UPDATE TOP (1) dbo.Markers SET label = ? WHERE id = ?"
    probe = READ.replace("WHERE", "WHERE label = ? AND")
    args = dict(database="Reports", test_sql=probe, test_parameters=data,
                set_parameters=data, test=False, confirm=True)
    for invalid in [update.replace("TOP (1)", ""), update.replace("(1)", "(2)"),
                    update.replace("label", "id")]:
        assert module.apply(**args, set_sql=invalid)["result"] is False
    assert not sql.mock_calls
    sql.query.side_effect = [row(0), row(1), row(0), row(1), row(1), row(1)]
    preview = module.apply(**{**args, "test": True}, set_sql=update)
    assert preview["result"] is True and preview["status"] == "planned" and preview["phase"] == "preview"
    assert preview["changes"] == {} and preview["plan"] == {"compliant": {"old": False, "new": True}}
    sql.execute.assert_not_called()
    result = module.apply(**args, set_sql=update)
    assert result["result"] is True and result["status"] == "applied" and result["phase"] == "verify"
    assert result["changes"] == preview["plan"]
    repeat = module.apply(**args, set_sql=update)
    assert repeat["result"] is True and repeat["status"] == "noop" and repeat["phase"] == "read"
    assert not repeat["changes"]
    assert sql.query.call_count == 6
    sql.execute.assert_called_once_with(statement=update, parameters=tuple(data), confirm=True,
                                       **TARGET)
    assert "sentinel" not in str(result) + caplog.text


def pinned(path, text):
    data = text.encode("utf-8")
    path.write_bytes(data)
    return {"path": str(path), "sha256": hashlib.sha256(data).hexdigest()}


@pytest.mark.skipif(os.name != "nt", reason="Windows fixed-drive checks")
def test_pinned_inputs_loaded_once_before_sql(api, tmp_path):
    module, sql = api
    probe = pinned(tmp_path / "probe.sql", READ)
    path = tmp_path / "set.sql"
    change = pinned(path, WRITE)
    options = dict(OPTIONS, test_sql=probe, set_sql=change)
    counts = iter([0, 1])

    def read(**kwargs):
        path.write_text("sentinel", encoding="utf-8")
        return row(next(counts))

    sql.query.side_effect = read
    report = module.apply(**options, test=False, confirm=True)
    assert report["result"] is True
    sql.execute.assert_called_once_with(statement=WRITE, parameters=(7,), confirm=True, **TARGET)
    sql.reset_mock()
    result = module.apply(**options)
    assert result["result"] is False and "sentinel" not in str(result)
    assert not sql.mock_calls


@pytest.mark.parametrize("path", [
    "https://server/p.sql", "salt://p.sql", "p.sql", "C:p.sql", r"\\server\p.sql",
    r"\\?\C:\p.sql", "C:/../p.sql", "C:/NUL.sql", "C:/test.sql:ads.sql", "C:/file.txt",
])
def test_nonlocal_and_special_paths_rejected_before_io(api, path, monkeypatch):
    from pathlib import Path

    module, sql = api
    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", lambda *_: pytest.fail("Touched untrusted path"))
        report = module.get("Reports", {"path": path, "sha256": "0" * 64})
    assert report["result"] is False
    assert not sql.mock_calls


def test_missing_pin_extra_keys_and_oversize(api, tmp_path):
    module, sql = api
    large = pinned(tmp_path / "large.sql", READ + " " * 65536)
    spec = pinned(tmp_path / "read.sql", READ)
    for wrong in [large, {"path": spec["path"]}, {**spec, "url": "sentinel"},
                  {**spec, "sha256": "0" * 64}, {**spec, "sha256": "xyz"}]:
        result = module.test("Reports", wrong, [7])
        assert result["result"] is False and "sentinel" not in str(result)
    assert not sql.mock_calls


@pytest.mark.skipif(os.name != "nt", reason="Windows file metadata")
@pytest.mark.parametrize("unsafe", ["mapped", "parent", "leaf"])
def test_refuse_nonlocal_or_reparse(api, tmp_path, monkeypatch, unsafe):
    import ctypes
    import stat
    from pathlib import Path
    from types import SimpleNamespace

    module, sql = api
    path = tmp_path / "probe.sql"
    probe = pinned(path, READ)
    original = Path.lstat

    def metadata(self):
        if self == (path.parent if unsafe == "parent" else path):
            info = original(self)
            return SimpleNamespace(st_mode=info.st_mode, st_size=info.st_size,
                                   st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return original(self)

    with monkeypatch.context() as patch:
        if unsafe == "mapped":
            patch.setattr(ctypes.windll.kernel32, "GetDriveTypeW", lambda _: 4)
        else:
            patch.setattr(Path, "lstat", metadata)
        report = module.get("Reports", probe, [7])
    assert report["result"] is False and not sql.mock_calls


def test_real_query_and_execute_with_recording_odbc(api, monkeypatch):
    from unittest.mock import MagicMock

    from saltext.mssql.modules import win_mssql_mod as core

    module, sql = api
    monkeypatch.setitem(module.__salt__, "win_mssql.query", core.query)
    monkeypatch.setitem(module.__salt__, "win_mssql.execute", core.execute)
    cursors = [MagicMock() for _ in range(2)]
    sessions = []
    for cursor, count in zip(cursors, (0, 1)):
        cursor.nextset.return_value = None
        cursor.description = [("VALUE",)]
        cursor.rowcount = 1
        cursor.fetchone.return_value = ("Reports", "saltext_mssql_reader")
        cursor.__iter__.return_value = [(count,)]
        session = Mock(autocommit=True)
        session.cursor.return_value = cursor
        sessions.append(session)
    connect = Mock(side_effect=sessions)
    monkeypatch.setattr(core, "_reader_connect", connect)
    args = dict(OPTIONS, test_sql=READ.upper(), set_sql=WRITE.upper())
    report = module.apply(**args, test=False, confirm=True)
    assert report["result"] is True
    assert connect.call_args_list == [call("MSSQLSERVER", 5, "Reports")] * 2
    for cursor, session in zip(cursors, sessions):
        assert "WITH NO REVERT" in cursor.execute.call_args_list[0].args[0]
        statement, values = cursor.execute.call_args.args
        assert READ.upper() in statement and values == (7,)
        session.close.assert_called_once_with()
    sql.connect.assert_called_once_with("MSSQLSERVER", {}, 5, "Reports", restricted_reader=True)
    writer = sql.connect.return_value
    assert writer.autocommit is False and writer.timeout == 30
    setup, probe, write, verify = writer.cursor.return_value.execute.call_args_list
    assert "sp_getapplock" in setup.args[0] and "Transaction" in setup.args[0]
    for operation in (probe, verify):
        statement, values = operation.args
        assert "HOLDLOCK" in statement and "EXECUTE AS USER" in statement and "REVERT" in statement
        assert "sys.database_permissions" in statement and values == ("Reports", 7)
    assert write == call(WRITE.upper(), (7,))
    writer.commit.assert_called_once_with()
    writer.close.assert_called_once_with()


@pytest.mark.parametrize("probe", [
    dict(row(0), rows=[{"value": 0, "extra": "sentinel"}]),
    dict(row(0), columns={"value": 0}),
    dict(row(0), rows=({"value": 0},)),
])
def test_ambiguous_probe_cannot_authorize_write(api, probe):
    module, sql = api
    sql.query.side_effect = [probe, row(1)]
    report = module.apply(**OPTIONS, test=False, confirm=True)
    assert report["result"] is False and report["error"]["code"] == "ReadError"
    assert "sentinel" not in repr(report)
    sql.execute.assert_not_called()



@pytest.mark.parametrize("count", [0, 2, True, 1.0, None, -2])
def test_readback_cannot_override_contradictory_write_count(api, count):
    module, sql = api
    sql.query.side_effect = [row(0), row(1)]
    sql.execute.return_value = {"result": True, "rowcount": count}
    result = module.apply(**OPTIONS, test=False, confirm=True)
    assert result["result"] is False and result["error"]["code"] == "VerificationError"
    assert result["set_executed"] is True and result["status"] == "failed" and not result["changes"]
    assert sql.query.call_count == 1 and sql.execute.call_count == 1
    sql.connect.return_value.rollback.assert_called_once()
    sql.connect.return_value.commit.assert_not_called()


def test_unknown_odbc_count_requires_matching_readback(api):
    module, sql = api
    sql.query.side_effect = [row(0), row(1)]
    sql.execute.return_value = {"result": True, "rowcount": -1}
    result = module.apply(**OPTIONS, test=False, confirm=True)
    assert result["result"] is True and sql.query.call_count == 2


@pytest.mark.parametrize("options", [{"test_sql": READ + "\x1c"}, {"set_sql": "\x1f" + WRITE}])
def test_control_separators_are_not_stripped_for_preview(api, options):
    module, sql = api
    sql.query.return_value = row(0)
    result = module.apply(**{**OPTIONS, **options})
    assert result["result"] is False and result["error"]["code"] == "InvalidInput"
    assert not sql.mock_calls


@pytest.mark.parametrize("stage", ["lock", "verification", "commit", "rollback"])
def test_transaction_failure_has_no_replay(api, stage):
    module, sql = api
    sql.query.return_value = row(0)
    conn = sql.connect.return_value
    cursor = conn.cursor.return_value
    if stage == "lock":
        cursor.execute.side_effect = RuntimeError("private")
    elif stage == "commit":
        conn.commit.side_effect = RuntimeError("private")
    else:
        cursor.fetchmany.side_effect = [[(0,)], [(2,)]]
        if stage == "rollback":
            conn.rollback.side_effect = RuntimeError("private")
    result = module.apply(**OPTIONS, test=False, confirm=True)
    assert result["result"] is False and "private" not in str(result)
    assert result["status"] == ("uncertain" if stage in ("commit", "rollback") else "failed")
    assert sql.execute.call_count == (0 if stage == "lock" else 1)
    conn.rollback.assert_called_once()
    sql.query.assert_called_once()


def test_two_clients_recheck_the_marker_after_lock(api):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Lock

    module, sql = api
    first_reads = Barrier(2)
    lock = Lock()
    writes = []
    sessions = []

    def query(**kwargs):
        if not writes:
            first_reads.wait(timeout=5)
            return row(0)
        return row(len(writes))

    def connect(*args, **kwargs):
        conn = Mock(autocommit=True)
        sessions.append(conn)
        cursor = conn.cursor.return_value
        cursor.nextset.return_value = False
        cursor.rowcount = 1

        def execute(statement, params=()):
            if "sp_getapplock" in statement:
                assert lock.acquire(timeout=5)
            elif "HOLDLOCK" in statement:
                assert lock.locked()
                cursor.fetchmany.return_value = [(len(writes),)]
            elif statement == WRITE:
                assert lock.locked()
                writes.append(params)
            else:
                pytest.fail("Unexpected SQL")

        cursor.execute.side_effect = execute
        conn.commit.side_effect = conn.rollback.side_effect = lock.release
        return conn

    sql.connect.side_effect = connect
    sql.query.side_effect = query
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: module.apply(**OPTIONS, test=False, confirm=True), range(2)))
    assert sorted(result["status"] for result in results) == ["applied", "noop"]
    assert writes == [(7,)] and len(sessions) == 2 and not lock.locked()