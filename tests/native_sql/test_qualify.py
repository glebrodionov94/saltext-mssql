"""Offline guard tests. Collection never opts into SQL access."""

import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from . import qualify as q


def options(**overrides):
    defaults = dict(
        local_reviewed=True,
        host="LAB",
        instance="MSSQLSERVER",
        build="15.0.2000.5",
        driver="17",
        lane="windows",
        trust_lab_certificate=False,
        sha256="a" * 64,
        write_to=None,
    )
    return SimpleNamespace(**{**defaults, **overrides})


def test_local_review_and_exact_write_consent(monkeypatch):
    for key in q.CI_KEYS:
        monkeypatch.delenv(key, raising=False)
    q.guard(options(), "lab")
    consent = r"LAB\MSSQLSERVER@15.0.2000.5"
    q.guard(options(lane="database", write_to=consent), "LAB")
    for invalid in (
        options(local_reviewed=False),
        options(host="OTHER"),
        options(instance=r"other\DB"),
        options(build="15"),
        options(build="13.0.1.1"),
        options(write_to=consent),
        options(lane="database"),
        options(lane="database", write_to=consent, instance="OTHER"),
    ):
        with pytest.raises(q.Refused):
            q.guard(invalid, "LAB")
    for key in q.CI_KEYS:
        monkeypatch.setenv(key, "pull_request_target")
        with pytest.raises(q.Refused):
            q.guard(options(), "LAB")
        monkeypatch.delenv(key)


@pytest.mark.parametrize("field", ["machine_name", "product_version", "instance_name"])
def test_live_metadata_must_match(field):
    row = dict(machine_name="lab", product_version="15.0.2000.5", instance_name=None)
    q.verify_server(options(), row)
    with pytest.raises(q.Refused):
        q.verify_server(options(), {**row, field: "unexpected"})


def test_fail_closed_and_never_serialize_errors():
    def failure(*_):
        raise RuntimeError("private-login;PWD=SECRET")

    for action, expected in (
        (failure, "failed"),
        (lambda *_: None, "failed"),
        (lambda *_: (_ for _ in ()).throw(q.Unavailable()), "unavailable"),
    ):
        result = q.run(options(), action)
        assert result["status"] == expected
        assert result["executed"] == 0
        assert "SECRET" not in json.dumps(result)
    assert q.run(options(local_reviewed=False), failure)["status"] == "skipped"
    assert q.run(options(), lambda *_: True)["status"] == "passed"


def test_missing_driver_requires_exact_sanitized_ping_error(monkeypatch):
    from saltext.mssql.modules import win_mssql_mod as api
    from saltext.mssql.utils import _connection

    provider = SimpleNamespace(
        drivers=lambda: ["ODBC Driver 17 for SQL Server"],
        connect=lambda *a, **kw: pytest.fail("unexpected connection"),
    )
    monkeypatch.setitem(sys.modules, "pyodbc", provider)
    monkeypatch.setattr(_connection, "require_windows", lambda: None)
    cfg = {"driver": "ODBC Driver 18 for SQL Server"}
    pillar = {"win_mssql": {"instances": {"MSSQLSERVER": cfg}}}
    monkeypatch.setattr(api, "__pillar__", pillar, raising=False)
    result = api.ping(timeout=2)
    assert result["error"] == "Required Microsoft ODBC Driver 18 or 17 not found"
    q.negative("driver-missing", result)
    for wrong in (
        {**result, "result": True},
        {**result, "error": result["error"] + ". Detected: []"},
        {**result, "error": "Microsoft ODBC Driver 18 or 17 not found. Detected: []"},
        {**result, "error": "ODBC driver enumeration failed"},
    ):
        with pytest.raises(q.Refused):
            q.negative("driver-missing", wrong)


@pytest.mark.parametrize(
    "lane,code",
    [
        ("timeout", "HYT00"),
        ("timeout", "HYT01"),
        ("service-down", "08001"),
        ("service-down", "HYT00"),
        ("service-down", "HYT01"),
    ],
)
def test_only_expected_sqlstate_counts(lane, code):
    q.negative(lane, {"result": False, "sqlstate": code, "error": "ODBC connection failed"})


@pytest.mark.parametrize("lane", ["timeout", "service-down"])
def test_raw_diagnostics_cannot_qualify(lane):
    for wrong in (
        {"result": False, "error": "[HYT00] detail"},
        {"result": False, "sqlstate": "28000", "error": "[HYT00] detail"},
        {"result": False, "sqlstate": "HYT00 detail"},
        {"result": False, "sqlstate": "HY008"},
        {"result": True, "sqlstate": "HYT01"},
        {"sqlstate": "HYT00"},
        {},
    ):
        with pytest.raises(q.Refused):
            q.negative(lane, wrong)


def test_connection_failure_is_not_a_timeout():
    with pytest.raises(q.Refused):
        q.negative("timeout", {"result": False, "sqlstate": "08001"})


class Fixture:
    def __init__(self, fail_at=None):
        self.current = None
        self.fail_at = fail_at
        self.calls = []

    def identity(self, name):
        assert name.startswith("SaltLab_")
        return self.current

    def state(self, name, operation, preview, expected):
        self.calls.append((operation, preview))
        assert self.current == expected
        if len(self.calls) == self.fail_at:
            raise RuntimeError("state failed")
        if operation == "absent":
            changes = {"database": {"old": name, "new": None}}
            if not preview:
                self.current = None
        elif self.current is None:
            changes = {"database": {"old": None, "new": name}}
            if not preview:
                self.current = (5, "stamp", "guid")
        else:
            changes = {}
        return {"result": None if preview and changes else True, "changes": changes}


def test_owned_cleanup_even_after_failed_repeat():
    fixture = Fixture(fail_at=3)
    report = {}
    with pytest.raises(RuntimeError):
        q.lifecycle(fixture, report)
    assert fixture.current is None
    assert report["cleanup"] == "verified"
    assert fixture.calls[-2:] == [("absent", True), ("absent", False)]


def test_complete_repeat_and_cleanup():
    fixture = Fixture()
    q.lifecycle(fixture, {})
    assert fixture.calls == [("present", True), ("present", False)] * 2 + [
        ("absent", True),
        ("absent", False),
    ]
    assert fixture.current is None


def test_never_adopt_existing_replaced_or_uncertain_database():
    class Replaced(Fixture):
        def state(self, *args):
            ret = super().state(*args)
            if len(self.calls) == 3:
                self.current = (5, "stamp", "another-guid")
            return ret

    class Uncertain(Fixture):
        def state(self, *args):
            ret = super().state(*args)
            if len(self.calls) == 2:
                ret["result"] = False
            return ret

    existing = Fixture()
    existing.current = (5, "stamp", "guid")
    for fixture in (existing, Replaced(), Uncertain()):
        with pytest.raises(q.Refused):
            q.lifecycle(fixture, {})
        assert fixture.current is not None
        assert all(op != "absent" for op, _ in fixture.calls)
    assert not existing.calls


def test_guarded_executor_rejects_preview_replacement_and_extra_ddl():
    class Target:
        current = None
        executed = []

        def identity(self, name):
            return self.current

        def execute(self, statement):
            self.executed.append(statement)

    target = Target()
    approved = options(lane="database", write_to=r"LAB\MSSQLSERVER@15.0.2000.5")
    name = "SaltLab_" + "a" * 32
    statement = f"CREATE DATABASE [{name}]"
    for preview, expected, ddl in (
        (True, None, statement),
        (False, None, "DROP DATABASE [master]"),
        (False, (5, "stamp", "guid"), f"DROP DATABASE [{name}]"),
    ):
        operation = "absent" if expected else "present"
        execute = q.executor(target, approved, name, operation, preview, expected)
        with pytest.raises(q.Refused):
            execute(ddl, instance_name="MSSQLSERVER", confirm=True)
    assert target.executed == []
    execute = q.executor(target, approved, name, "present", False, None)
    execute(statement, instance_name="MSSQLSERVER", confirm=True)
    with pytest.raises(q.Refused):
        execute(statement, instance_name="MSSQLSERVER", confirm=True)
    assert target.executed == [statement]


@pytest.mark.parametrize("local_reviewed,consent", [(False, None), (True, "OTHER")])
def test_ddl_rechecks_write_gate(local_reviewed, consent):
    target = SimpleNamespace(identity=lambda _: None, execute=lambda _: pytest.fail("DDL"))
    args = options(lane="database", local_reviewed=local_reviewed, write_to=consent)
    name = "SaltLab_" + "b" * 32
    with pytest.raises(q.Refused):
        q.executor(target, args, name, "present", False, None)(
            f"CREATE DATABASE [{name}]", instance_name="MSSQLSERVER", confirm=True
        )


def test_identity_with_sanitized_adapter():
    from saltext.mssql.utils import _odbc

    name = "SaltLab_" + "a" * 32
    rows = []

    class Cursor:
        def execute(self, statement, param):
            assert "d.name = ?" in statement and param == name

        def __iter__(self):
            return iter(rows)

        def close(self):
            pass

    provider = SimpleNamespace(connect=lambda *a, **kw: SimpleNamespace(cursor=Cursor))
    db = q.Database(options(), None, _odbc.open_connection(provider, "", 2))
    assert db.identity(name) is None
    rows.append((5, "stamp", "guid", "ONLINE", 1))
    assert db.identity(name) == (5, "stamp", "guid")
    rows[0] = (5, "stamp", "guid", "ONLINE", 0)
    with pytest.raises(q.Refused):
        db.identity(name)


def test_real_state_with_recording_boundary(monkeypatch):
    from saltext.mssql.states import win_mssql_database_mod as state

    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    monkeypatch.setattr(state, "__salt__", {}, raising=False)
    statements = []

    class Recording(q.Database):
        current = None

        def identity(self, name):
            return self.current

        def execute(self, statement, *params):
            statements.append(statement)
            from datetime import datetime
            self.current = (5, datetime(2026, 1, 1), "12345678-1234-1234-1234-123456789abc") if statement.startswith("CREATE") else None

        def info(self, name, **kwargs):
            if self.current is None:
                return {"result": True, "exists": False}
            number, created, guid = self.current
            return {"result": True, "exists": True, "database": {
                "name": name, "database_id": number, "create_date": created.isoformat(), "database_guid": guid,
            }}

    args = options(lane="database", write_to=r"LAB\MSSQLSERVER@15.0.2000.5")
    target = Recording(args, SimpleNamespace(), None)
    target.api.database_info = target.info
    q.lifecycle(target, {})
    create, drop = statements
    assert create.startswith("CREATE DATABASE [SaltLab_")
    assert create.replace("CREATE", "DROP") + ";" in drop and "sp_getapplock" in drop


def test_side_by_side_selects_one_exact_match_and_sanitizes_edition():
    entry = dict(name="LAB2", build="16.0.1000.6", service_state="running", edition="Standard X")
    data = {
        "result": True,
        "instances": [{**entry, "name": "MSSQLSERVER"}, entry],
        "driver_versions": {"ODBC Driver 17 for SQL Server": "2017.1.1.0"},
    }
    args = options(instance="LAB2", build=entry["build"])
    api = SimpleNamespace(discover=lambda: data)
    report = {}
    q.environment(args, api, report)
    assert report["side_by_side"] and report["instance"] == "named"
    assert report["edition"] == "standard" and "LAB2" not in json.dumps(report)
    entry["build"] = "15.0.2000.5"
    with pytest.raises(q.Refused):
        q.environment(args, api, report)


@pytest.fixture
def lab(monkeypatch):
    """Exercise native dispatch with no Windows, wheel or network access."""
    from saltext.mssql.modules import win_mssql_mod as api

    for key in q.CI_KEYS:
        monkeypatch.delenv(key, raising=False)
    sql = dict(
        authentication="SQL",
        original_login="private-user",
        login_name="private-user",
        sysadmin=0,
        alter_settings=0,
        create_database=0,
    )
    configuration = {"status": "missing"}
    fixture = SimpleNamespace(tty=True, prompts=[], sql=sql, configuration=configuration)
    server = dict(machine_name="LAB", instance_name=None, product_version=options().build)
    provider = SimpleNamespace(pooling=True)
    monkeypatch.setitem(sys.modules, "pyodbc", provider)
    monkeypatch.setitem(sys.modules, "win32api", SimpleNamespace(GetComputerName=lambda: "LAB"))
    stdin = SimpleNamespace(isatty=lambda: fixture.tty)
    monkeypatch.setattr(q, "sys", SimpleNamespace(platform="win32", stdin=stdin))
    monkeypatch.setattr(q, "verify_wheel", lambda _: q.Path(api.__file__).resolve().parent)
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    target = dict(
        name="MSSQLSERVER", build=options().build, service_state="running", edition="Standard"
    )
    discovery = dict(
        result=True,
        instances=[target],
        driver_versions={"ODBC Driver 17 for SQL Server": "2017.1.1.0"},
    )
    probe = dict(result=True, sql=sql, requirements={"configuration": configuration})
    monkeypatch.setattr(api, "discover", lambda: discovery)
    monkeypatch.setattr(api, "server_info", lambda _: dict(result=True, server=server))
    monkeypatch.setattr(api, "prerequisites", lambda _: probe)
    listing = dict(result=True, databases=[{"name": "master"}])
    monkeypatch.setattr(api, "database_list", lambda *a, **kw: listing)

    def prompt(label):
        fixture.prompts.append(label)
        return {"Login: ": "private-user", "Password: ": "private-password"}[label]

    fixture.catalog = MagicMock()
    result = fixture.catalog.cursor.return_value.execute.return_value
    result.fetchone.return_value = ("LAB", None, options().build, 50)
    result.__iter__.return_value = [("master",)]
    fixture.connections = [fixture.catalog]

    def connect(instance, pillar):
        assert instance == "MSSQLSERVER" and not provider.pooling
        fixture.cfg = pillar["win_mssql"]["instances"][instance]
        return fixture.connections.pop(0)

    monkeypatch.setattr(q.getpass, "getpass", prompt)
    monkeypatch.setattr(api, "connect", connect)
    return fixture


def test_limited_sql_uses_private_login_and_restricted_catalog(lab):
    report = q.run(options(lane="limited-sql"), q.native)
    assert report["status"] == "passed" and report["executed"] == 1
    assert "limited-sql" in q.LANES and report["lane"] == "limited-sql"
    assert lab.prompts == ["Login: ", "Password: "]
    assert lab.cfg["authentication"] == "sql" and lab.cfg["password"] == "private-password"
    lab.catalog.close.assert_called_once()
    assert "private-" not in json.dumps(report)


@pytest.mark.parametrize(
    "field,value",
    [
        ("authentication", "NTLM"),
        ("original_login", "other"),
        ("login_name", "other"),
        ("sysadmin", 1),
        ("alter_settings", 1),
        ("create_database", 1),
        ("create_database", None),
    ],
)
def test_limited_sql_requires_same_restricted_identity(lab, field, value):
    lab.sql[field] = value
    report = q.run(options(lane="limited-sql"), q.native)
    assert report["status"] == "failed" and report["stage"] == "permissions"
    assert not report["executed"] and "private-" not in json.dumps(report)
    lab.catalog.cursor.assert_not_called()


def test_limited_sql_requires_tty_and_explicit_missing_status(lab):
    args = options(lane="limited-sql")
    lab.tty = False
    assert q.run(args, q.native)["status"] == "unavailable"
    assert not lab.prompts
    lab.tty = True
    lab.configuration["status"] = "unknown"
    assert q.run(args, q.native)["status"] == "failed"


def test_limited_still_requires_windows(lab):
    args = options(lane="limited")
    assert q.run(args, q.native)["status"] == "failed"
    lab.sql["authentication"] = "KERBEROS"
    assert q.run(args, q.native)["status"] == "passed"
    assert not lab.prompts


@pytest.fixture
def delayed(lab):
    from saltext.mssql.utils import _odbc

    lab.sql["authentication"] = "NTLM"
    session = MagicMock()
    session.pin = ("LAB", None, options().build, 51)
    session.recovered = session.pin
    session.error = RuntimeError("HYT00", "private-diagnostics")
    session.statements = []
    session.cursors = []

    def cursor():
        handle = MagicMock()
        session.cursors.append(handle)
        seconds = session.timeout

        def execute(statement):
            session.statements.append((seconds, statement))
            if "SERVERPROPERTY" in statement and "@@SPID" in statement:
                handle.fetchone.return_value = (
                    session.pin if len(session.statements) == 1 else session.recovered
                )
            elif statement == "WAITFOR DELAY '00:00:03'":
                if session.error is not None:
                    raise session.error
            else:
                pytest.fail("unexpected SQL")

        handle.execute.side_effect = execute
        handle.nextset.return_value = False
        return handle

    session.cursor.side_effect = cursor
    provider = SimpleNamespace(connect=lambda *a, **kw: session)
    lab.connections.append(_odbc.open_connection(provider, "", 5))
    return session


def test_statement_timeout_and_same_session_recovery(lab, delayed):
    report = q.run(options(lane="statement-timeout"), q.native)
    assert report["status"] == "passed" and report["executed"] == 1
    assert "statement-timeout" in q.LANES and report["lane"] == "statement-timeout"
    assert report["sqlstate"] == "HYT00" and report["recovery"] == "verified"
    assert "private-" not in json.dumps(report) and not lab.prompts
    lab.catalog.close.assert_called_once()
    before, wait, after = delayed.statements
    assert wait == (1, "WAITFOR DELAY '00:00:03'")
    assert before == after and 0 < before[0] <= 15
    assert len(delayed.cursors) == 3
    for cursor in delayed.cursors:
        cursor.close.assert_called_once()
    delayed.close.assert_called_once()


@pytest.mark.parametrize("code", [None, "HYT01", "HY008", "08001", "[HYT00] detail"])
def test_only_actual_statement_timeout_qualifies(delayed, code):
    delayed.error = None if code is None else RuntimeError(code, "private-diagnostics HYT00")
    report = q.run(options(lane="statement-timeout"), q.native)
    assert report["status"] == "failed" and not report["executed"]
    assert report["stage"] == "statement-timeout" and "sqlstate" not in report
    assert "private-" not in json.dumps(report)
    delayed.close.assert_called_once()


def test_delay_requires_matching_session(delayed):
    delayed.pin = ("other-host", None, options().build, 51)
    report = q.run(options(lane="statement-timeout"), q.native)
    assert report["status"] == "failed" and not report["executed"]
    assert report["stage"] == "statement-identity"
    assert len(delayed.statements) == 1 and "WAITFOR" not in delayed.statements[0][1]
    delayed.close.assert_called_once()


@pytest.mark.parametrize("recovered", [None, ("LAB", None, options().build, 52)])
def test_timeout_without_same_session_recovery_fails(delayed, recovered):
    delayed.recovered = recovered
    report = q.run(options(lane="statement-timeout"), q.native)
    assert report["status"] == "failed" and not report["executed"]
    assert report["stage"] == "statement-recovery" and "recovery" not in report
    delayed.close.assert_called_once()


@pytest.mark.parametrize("lane", ["limited-sql", "statement-timeout"])
def test_read_lanes_fail_before_prompts_or_sql(lab, lane, monkeypatch):
    for overrides in ({"host": "other"}, {"write_to": q.write_target(options())}):
        assert q.run(options(lane=lane, **overrides), q.native)["status"] == "failed"
    monkeypatch.setenv("CI", "true")
    assert q.run(options(lane=lane), q.native)["status"] == "failed"
    assert not lab.prompts
    lab.catalog.cursor.assert_not_called()


def test_unknown_lane_cannot_fall_back_to_windows(lab):
    lab.sql["authentication"] = "NTLM"
    assert q.run(options(lane="statement_timeout"), q.native)["status"] == "failed"
    lab.catalog.cursor.assert_not_called()


@pytest.fixture
def stopped(lab, monkeypatch):
    """Use the real ping and connection builder with inert SCM and ODBC providers."""
    from saltext.mssql.modules import win_mssql_mod as api
    from saltext.mssql.utils import _connection

    monkeypatch.setattr(api, "connect", _connection.connect)
    monkeypatch.setattr(_connection, "require_windows", lambda: None)
    driver = "ODBC Driver 17 for SQL Server"
    provider = sys.modules["pyodbc"]
    provider.drivers = lambda: [driver]
    provider.Error = RuntimeError
    provider.connect = MagicMock(side_effect=provider.Error("08001", "private-diagnostic"))
    scm = MagicMock(SERVICE_STOPPED=1, SERVICE_QUERY_STATUS=4, SC_MANAGER_CONNECT=1)
    scm.QueryServiceStatus.return_value = (16, 1, 0, 0, 0, 0, 0)
    monkeypatch.setitem(sys.modules, "win32service", scm)
    data = api.discover()
    row = data["instances"][0]
    row.update(
        name="LAB2",
        service_name="MSSQL$LAB2",
        server=r"localhost\LAB2",
        instance_id="MSSQL15.LAB2",
        service_state="stopped",
        endpoints={"shared_memory": True},
    )
    return SimpleNamespace(
        row=row,
        data=data,
        scm=scm,
        api=api,
        connect=provider.connect,
        provider=provider,
        args=options(lane="service-down", instance="LAB2"),
    )


@pytest.mark.parametrize(
    "change",
    [
        {"service_name": "MSSQL$LAB20"},
        {"service_name": "SQLAgent$LAB2"},
        {"service_name": None},
        {"server": r"OTHER\LAB2"},
        {"server": "localhost"},
        {"instance_id": ""},
    ],
)
def test_stopped_requires_exact_local_service_before_ping(stopped, change):
    stopped.row.update(change)
    report = q.run(stopped.args, q.native)
    stopped.connect.assert_not_called()
    assert report["status"] == "failed" and report["executed"] == 0


@pytest.mark.parametrize("default", [False, True])
def test_stopped_brackets_one_local_login_without_sql(stopped, default):
    if default:
        stopped.args.instance = "MSSQLSERVER"
        stopped.row.update(
            name="MSSQLSERVER",
            server="localhost",
            instance_id="MSSQL15.MSSQLSERVER",
            service_name="MSSQLSERVER",
        )
    scm = stopped.scm
    states = []

    def query(handle):
        assert handle is scm.OpenService.return_value
        states.append(stopped.connect.call_count)
        return (16, 1, 0, 0, 0, 0, 0)

    scm.QueryServiceStatus.side_effect = query
    report = q.run(stopped.args, q.native)
    assert report["status"] == "passed" and report["executed"] == 1
    assert states == [0, 1]
    scm.OpenSCManager.assert_called_once_with(None, None, scm.SC_MANAGER_CONNECT)
    scm.OpenService.assert_called_once_with(
        scm.OpenSCManager.return_value, stopped.row["service_name"], scm.SERVICE_QUERY_STATUS
    )
    assert scm.CloseServiceHandle.call_count == 2
    stopped.connect.assert_called_once()
    endpoint = "lpc:." if default else r"lpc:.\LAB2"
    connection = stopped.connect.call_args.args[0]
    assert f";SERVER={{{endpoint}}};" in connection
    assert connection.count("SERVER=") == 1 and "Trusted_Connection=yes;" in connection
    assert stopped.connect.call_args.kwargs == {"timeout": 2, "autocommit": True}
    assert stopped.provider.connect is stopped.connect
    assert report["sqlstate"] == "08001" and report["service_state"] == "stopped"
    assert report["transport"] == "shared-memory" and report["writes"] == 0
    assert "private-" not in json.dumps(report) and "LAB2" not in json.dumps(report)


@pytest.mark.parametrize("state", ["running", "unavailable", "paused", "stopping", None])
def test_stopped_unknown_or_active_is_not_an_outage(stopped, state):
    stopped.row["service_state"] = state
    report = q.run(stopped.args, q.native)
    assert report["status"] == "unavailable" and report["executed"] == 0
    stopped.connect.assert_not_called()


@pytest.mark.parametrize("state", [4, 3, True, OSError("private-scm")])
def test_stopped_requires_positive_scm_observation(stopped, state):
    if isinstance(state, Exception):
        stopped.scm.QueryServiceStatus.side_effect = state
    else:
        stopped.scm.QueryServiceStatus.return_value = (16, state, 0, 0, 0, 0, 0)
    report = q.run(stopped.args, q.native)
    assert report["status"] == "unavailable" and report["executed"] == 0
    assert "private-" not in json.dumps(report)
    stopped.connect.assert_not_called()
    assert stopped.scm.CloseServiceHandle.call_count == 2


@pytest.mark.parametrize("setting", [None, False, 1])
def test_stopped_disabled_or_unknown_transport_is_unavailable(stopped, setting):
    stopped.row["endpoints"]["shared_memory"] = setting
    report = q.run(stopped.args, q.native)
    assert report["status"] == "unavailable" and report["executed"] == 0
    stopped.connect.assert_not_called()


@pytest.mark.parametrize("after", [(16, 4), OSError("private-scm")])
def test_stopped_drift_after_ping_is_failure(stopped, after):
    stopped.scm.QueryServiceStatus.side_effect = [(16, 1), after]
    report = q.run(stopped.args, q.native)
    stopped.connect.assert_called_once()
    assert report["status"] == "failed" and report["stage"] == "service-recheck"
    assert report["executed"] == 0 and "private-" not in json.dumps(report)


@pytest.mark.parametrize("field", ["instance_id", "service_name", "server", "name"])
def test_stopped_rejects_ambiguous_side_by_side_identity(stopped, field):
    other = dict(
        name="OTHER",
        service_name="MSSQL$OTHER",
        server=r"localhost\OTHER",
        instance_id="MSSQL15.OTHER",
    )
    other[field] = stopped.row[field].lower()
    stopped.data["instances"].append(other)
    report = q.run(stopped.args, q.native)
    assert report["status"] == "failed" and report["executed"] == 0
    stopped.connect.assert_not_called()


def test_stopped_absent_observation_is_unavailable(stopped):
    del stopped.row["service_state"]
    report = q.run(stopped.args, q.native)
    assert report["status"] == "unavailable" and report["executed"] == 0
    stopped.connect.assert_not_called()


def test_stopped_correct_side_by_side_target(stopped):
    stopped.data["instances"].insert(
        0,
        dict(
            name="OTHER",
            service_name="MSSQL$OTHER",
            server=r"localhost\OTHER",
            instance_id="MSSQL15.OTHER",
            service_state="running",
        ),
    )
    stopped.args.instance = "lab2"
    report = q.run(stopped.args, q.native)
    assert report["status"] == "passed" and report["side_by_side"] is True
    assert r"SERVER={lpc:.\lab2};" in stopped.connect.call_args.args[0]


def test_stopped_unexpected_login_closed_before_any_query(stopped):
    stopped.connect.side_effect = None
    session = stopped.connect.return_value
    report = q.run(stopped.args, q.native)
    assert report["status"] == "failed" and report["executed"] == 0
    session.close.assert_called_once_with()
    session.cursor.assert_not_called()


@pytest.mark.parametrize("state", ["28000", "HYT00 detail", "S1T00", "HY008"])
def test_stopped_unrelated_login_error_not_credited(stopped, state):
    stopped.connect.side_effect = stopped.provider.Error(state, "private-[08001]")
    report = q.run(stopped.args, q.native)
    assert report["status"] == "failed" and report["stage"] == "negative-ping"
    assert report["executed"] == 0 and "private-" not in json.dumps(report)


@pytest.mark.parametrize("fake", ["missing", "wrong-state", "retry", "remote"])
def test_stopped_rejects_false_ping_evidence(stopped, monkeypatch, fake):
    real_ping = stopped.api.ping

    def ping(instance, timeout):
        if fake == "remote":
            with pytest.raises(q.Refused):
                stopped.provider.connect("SERVER=other;", timeout=timeout, autocommit=True)
        elif fake != "missing":
            real_ping(instance, timeout)
            if fake == "retry":
                real_ping(instance, timeout)
        return {"result": False, "sqlstate": "HYT01" if fake == "wrong-state" else "08001"}

    monkeypatch.setattr(stopped.api, "ping", ping)
    report = q.run(stopped.args, q.native)
    assert report["status"] == "failed" and report["executed"] == 0
    assert stopped.connect.call_count == (0 if fake in ("remote", "missing") else 1)
    assert stopped.provider.connect is stopped.connect
