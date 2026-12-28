"""Synthetic Salt Pillar and driver boundaries, never a live secret or SQL call."""

import sys
from unittest.mock import MagicMock

import pytest
import salt.loader
import salt.modules.sdb
import salt.renderers.yaml
import salt.utils.templates

from saltext.mssql.modules import win_mssql_mod as api
from saltext.mssql.utils import _connection

MARKER = "SyntheticOnly8"
DRIVER = "ODBC Driver 18 for SQL Server"
PILLAR = """win_mssql:
  instances:
    MSSQLSERVER:
      authentication: sql
      username: fixture
      password: {{ salt['sdb.get']('sdb://fixture/sql/password', strict=True) | tojson }}
"""


@pytest.fixture
def odbc(monkeypatch):
    driver = MagicMock()
    driver.drivers.return_value = [DRIVER]
    monkeypatch.setitem(sys.modules, "pyodbc", driver)
    monkeypatch.setattr(_connection, "require_windows", lambda: None)
    return driver


def profile(**cfg):
    return {"win_mssql": {"instances": {"MSSQLSERVER": cfg}}}


def assert_clean(*values):
    text = repr(values).casefold()
    for forbidden in (MARKER.lower(), "driver=", "pwd=", "uid=", "sdb://"):
        assert forbidden not in text


def render(monkeypatch, value):
    # Use Salt's Jinja, YAML and sdb.get. Only the backend loader is a fixture.
    opts = {"fixture": {"driver": "synthetic"}}
    monkeypatch.setattr(salt.renderers.yaml, "__opts__", opts, raising=False)
    get = MagicMock(return_value=value)
    monkeypatch.setattr(salt.modules.sdb, "__opts__", opts, raising=False)
    monkeypatch.setattr(salt.modules.sdb, "__utils__", {}, raising=False)
    monkeypatch.setattr(salt.loader, "sdb", lambda *a, **kw: {"synthetic.get": get})
    context = {"opts": opts, "saltenv": "", "salt": {"sdb.get": salt.modules.sdb.get}}
    rendered = salt.utils.templates.render_jinja_tmpl(PILLAR, context)
    return salt.renderers.yaml.render(rendered), get


@pytest.mark.parametrize("value", ["sdb://fixture/" + MARKER, " SDB://other/id", " ", None, 42])
def test_invalid_sdb_result_never_reaches_driver(monkeypatch, odbc, caplog, value):
    pillar, get = render(monkeypatch, value)
    monkeypatch.setattr(api, "__pillar__", pillar, raising=False)
    result = api.ping()
    get.assert_called_once_with("sql/password", profile={"driver": "synthetic"})
    odbc.connect.assert_not_called()
    assert result["result"] is False
    assert_clean(result, caplog.text)


def test_single_resolution_preserves_password(monkeypatch, odbc, caplog):
    password = " " + MARKER + "};TrustServerCertificate=yes; "
    pillar, get = render(monkeypatch, password)
    monkeypatch.setattr(api, "__pillar__", pillar, raising=False)
    cursor = odbc.connect.return_value.cursor.return_value
    cursor.description = [("connected",)]
    cursor.__iter__.return_value = [(1,)]
    results = [api.ping(), api.ping()]
    assert all(r["connected"] for r in results)
    assert odbc.connect.call_count == 2
    get.assert_called_once_with("sql/password", profile={"driver": "synthetic"})
    for call in odbc.connect.call_args_list:
        assert call.args[0].endswith("UID={fixture};PWD={ " + MARKER + "}};TrustServerCertificate=yes; };")
    assert_clean(results, caplog.text)


@pytest.mark.parametrize("name", [None, "", " name", "erp ", "ERP,1444", "tcp:db", r"a\b",
                                  "a/b", "a;", "a}", "a\x00", "a\n", "a.b", "a" * 17, 1])
def test_local_name_required(odbc, name):
    with pytest.raises(ValueError):
        _connection.connect(name)
    odbc.connect.assert_not_called()


@pytest.mark.parametrize("cfg", [
    {"trust_server_certificate": value} for value in (None, "false", "true", 0, 1, [])
] + [
    {"encrypt": value} for value in (None, False, "false", "yes", 0, 1)
] + [
    {"server": "other"}, {"authentication": "windows", "password": MARKER},
    {"authentication": "sql", "username": "sdb://profile/name", "password": MARKER},
    {"driver": "custom"}, {"driver": ""}, {"driver": None},
])
def test_invalid_options_stop_before_driver(odbc, cfg):
    odbc.drivers.return_value.append("custom")
    with pytest.raises(ValueError):
        _connection.connect(pillar=profile(**cfg))
    odbc.drivers.assert_not_called()
    odbc.connect.assert_not_called()


@pytest.mark.parametrize("pillar", [
    [], {"_errors": [MARKER]}, {"win_mssql": None}, {"win_mssql": {"instances": []}},
    {"win_mssql": {"instances": {"MSSQLSERVER": None}}},
    {"win_mssql": {"instances": {"MSSQLSERVER": {}, "mssqlserver": {}}}},
])
def test_invalid_pillar_does_not_fall_back_to_service_identity(odbc, pillar):
    with pytest.raises(ValueError) as error:
        _connection.connect(pillar=pillar)
    assert_clean(error.value)
    odbc.connect.assert_not_called()


def test_default_windows_and_explicit_lab_opt_in(odbc):
    _connection.connect()
    default = odbc.connect.call_args.args[0]
    assert "SERVER={localhost};" in default
    assert "Encrypt=yes;TrustServerCertificate=no;" in default
    assert "Trusted_Connection=yes;" in default
    assert "UID=" not in default and "PWD=" not in default
    cfg = {"encrypt": True, "trust_server_certificate": True, "authentication": "sql",
           "username": "lab", "password": MARKER}
    _connection.connect("Erp", {"win_mssql": {"instances": {"ERP": cfg}}})
    named = odbc.connect.call_args.args[0]
    assert r"SERVER={localhost\Erp};" in named
    assert "Encrypt=yes;TrustServerCertificate=yes;" in named
    assert "Trusted_Connection" not in named
    assert "UID={lab};PWD={" + MARKER + "};" in named


@pytest.mark.parametrize("failure", ["drivers", "connect", "cursor", "execute", "read", "close"])
def test_driver_errors_at_salt_boundaries(monkeypatch, odbc, caplog, failure):
    from saltext.mssql.beacons import win_mssql_connection_mod as beacon
    from saltext.mssql.states import win_mssql_database_mod as state

    pillar = profile(authentication="sql", username="lab", password=MARKER)
    monkeypatch.setattr(api, "__pillar__", pillar, raising=False)
    monkeypatch.setattr(state, "__salt__", {"win_mssql.database_info": api.database_info},
                        raising=False)
    monkeypatch.setattr(state, "__opts__", {"test": True}, raising=False)
    from concurrent.futures import Future

    def submit(kind, opts, salt):
        future = Future()
        try:
            future.set_result(beacon._monitoring._sample(kind, opts, pillar))
        except Exception as exc:
            future.set_exception(exc)
        return future

    monkeypatch.setattr(beacon._monitoring, "_submit", submit)
    monkeypatch.setattr(beacon, "__salt__", {}, raising=False)
    context = {"win_mssql_connection:win_mssql_connection:MSSQLSERVER": "up"}
    monkeypatch.setattr(beacon, "__context__", context, raising=False)
    conn = odbc.connect.return_value
    cursor = conn.cursor.return_value
    cursor.description = [("connected",)]
    problem = RuntimeError("DRIVER={fixture};PWD=" + MARKER)
    methods = {"drivers": odbc.drivers, "connect": odbc.connect, "cursor": conn.cursor,
               "execute": cursor.execute, "read": cursor.__iter__, "close": conn.close}
    methods[failure].side_effect = problem
    result = api.ping()
    preview = state.present("Lab")
    assert not beacon.beacon([])
    events = beacon.beacon([])
    assert result["result"] is False and result["error_type"] == "ODBCError"
    assert preview["result"] is False and not preview["changes"]
    assert events[0]["status"] == "down" and events[0]["error"] == "SQL Server connectivity probe failed"
    assert_clean(result, preview, events, caplog.text)


def test_provider_error_has_no_chain(odbc):
    odbc.connect.side_effect = RuntimeError("DRIVER=fixture;PWD=" + MARKER)
    with pytest.raises(RuntimeError) as error:
        _connection.connect()
    assert_clean(error.value, error.value.__cause__, error.value.__context__)


def test_deferred_provider_error(odbc):
    raw = odbc.connect.return_value
    raw.cursor.return_value.execute.return_value = raw.cursor.return_value
    raw.cursor.return_value.nextset.side_effect = RuntimeError(MARKER)
    conn = _connection.connect()
    conn.timeout = 9
    conn.autocommit = False
    assert conn.timeout == raw.timeout == 9
    assert conn.autocommit is raw.autocommit is False
    with pytest.raises(RuntimeError) as error:
        conn.cursor().execute("SELECT 1").nextset()
    assert_clean(error.value)


def test_failing_pillar_provider(monkeypatch, odbc, caplog):
    class FailedProfile(dict):
        def get(self, key, default=None):
            if key == "password":
                raise RuntimeError("PWD=" + MARKER)
            return super().get(key, default)

    cfg = FailedProfile(authentication="sql", username="lab")
    pillar = {"win_mssql": {"instances": {"MSSQLSERVER": cfg}}}
    monkeypatch.setattr(api, "__pillar__", pillar, raising=False)
    result = api.ping()
    assert result["result"] is False
    odbc.connect.assert_not_called()
    assert_clean(result, caplog.text)


def test_returner_uses_only_job_metadata(monkeypatch, odbc, caplog, tmp_path):
    import json

    from saltext.mssql.returners import win_mssql_mod as returner

    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    odbc.connect.side_effect = RuntimeError("DRIVER={fixture};PWD=" + MARKER)
    result = api.ping()
    path = tmp_path / "summary.jsonl"
    opts = {"win_mssql.returner.path": str(path)}
    monkeypatch.setattr(returner, "__opts__", opts, raising=False)
    job = {"jid": "1", "id": "fixture", "fun": "win_mssql.ping", "success": False}
    returner.returner({**job, "return": result, "extra": MARKER})
    summary = json.loads(path.read_text(encoding="utf-8"))
    assert summary.pop("timestamp") and summary == {**job, "schema_version": 1, "instance_name": None}
    assert_clean(summary, result, caplog.text)


@pytest.mark.parametrize("mode", ["stderr", "exception", "unknown_code"])
def test_powershell_provider_failures(monkeypatch, caplog, mode):
    import subprocess

    from saltext.mssql.modules import win_mssql_host_mod as host
    from saltext.mssql.modules import win_mssql_reporting_mod as reporting
    from saltext.mssql.utils import _reporting_provider, _windows_provider

    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setattr(_windows_provider, "require_windows", lambda: None)
    monkeypatch.setattr(_reporting_provider, "require_windows", lambda: None)
    monkeypatch.setattr(host._settings, "engine", lambda name: {"instance": name})
    diagnostic = "DRIVER=fixture;PWD=" + MARKER
    run = MagicMock()
    if mode == "exception":
        run.side_effect = RuntimeError(diagnostic)
    else:
        run.return_value = subprocess.CompletedProcess(
            [], int(mode == "stderr"), ('{"error":"' + diagnostic + '"}').encode(), diagnostic.encode()
        )
    monkeypatch.setattr(subprocess, "run", run)
    results = [host.secure_connection_info(), reporting.info()]
    assert run.call_count == 2
    assert all(r["result"] is False and r["error"] for r in results)
    assert_clean(results, caplog.text)


@pytest.mark.parametrize("operation", ["commit", "rollback"])
def test_transaction_error_is_not_replayed(odbc, operation):
    conn = _connection.connect()
    method = getattr(odbc.connect.return_value, operation)
    method.side_effect = RuntimeError(MARKER)
    with pytest.raises(RuntimeError) as error:
        getattr(conn, operation)()
    method.assert_called_once_with()
    assert_clean(error.value)


@pytest.mark.parametrize("value", ["", "\x00", "bad\x00data", {}, False])
def test_malformed_password_rejected_before_driver(odbc, value):
    cfg = profile(authentication="sql", username="fixture", password=value)
    with pytest.raises(ValueError):
        _connection.connect(pillar=cfg)
    odbc.drivers.assert_not_called()
    odbc.connect.assert_not_called()


def test_missing_pinned_driver_never_falls_back(odbc):
    odbc.drivers.return_value = [DRIVER, MARKER]
    with pytest.raises(RuntimeError) as error:
        _connection.connect(pillar=profile(driver="ODBC Driver 17 for SQL Server"))
    assert_clean(error.value)
    odbc.connect.assert_not_called()
