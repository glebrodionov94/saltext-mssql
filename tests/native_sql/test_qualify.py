"""Offline guard tests. Collection never opts into SQL access."""

import json
import sys
from types import SimpleNamespace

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
            changes = {"removed": name}
            if not preview:
                self.current = None
        elif self.current is None:
            changes = {"created": name}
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

        def execute(self, statement):
            statements.append(statement)
            self.current = (5, "stamp", "guid") if statement.startswith("CREATE") else None

        def info(self, name, **kwargs):
            return {"result": True, "exists": self.current is not None, "database": {"name": name}}

    args = options(lane="database", write_to=r"LAB\MSSQLSERVER@15.0.2000.5")
    target = Recording(args, SimpleNamespace(), None)
    target.api.database_info = target.info
    q.lifecycle(target, {})
    create, drop = statements
    assert create.startswith("CREATE DATABASE [SaltLab_")
    assert drop == create.replace("CREATE", "DROP")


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
