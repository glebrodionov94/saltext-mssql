"""SQL-only credential lifecycle and pyodbc executor contract."""

import pytest

from saltext.mssql.modules import win_mssql_backup_mod as api
from saltext.mssql.states import win_mssql_backup_mod as state
from saltext.mssql.utils import _operation

NAME = "s3://store.invalid:9000/lab"
SECRET = "SentinelNoReturn"
ROW = {"name": NAME, "credential_identity": "S3 Access Key"}


ITEM = dict(id={"name": NAME}, scope={"instance_name": "MSSQLSERVER"}, settings={},
            state={"credential_identity": "S3 Access Key"})
CREATE = {"exists": {"old": False, "new": True}}
DROP = {"exists": {"old": True, "new": False}}


@pytest.fixture
def lab(monkeypatch):
    rows, writes = [], []
    profile = dict(endpoint="store.invalid:9000", bucket="lab", access_key_id="Test", secret_key_id=SECRET)
    pillar = {"win_mssql": {"s3": {"credentials": {"lab": profile}}}}
    monkeypatch.setattr(api, "__pillar__", pillar, raising=False)
    monkeypatch.setattr(api, "capabilities", lambda *_: {"result": True, "s3_backup_supported": True})

    def info(name, instance):
        item = dict(ITEM, id={"name": rows[0]["name"]},
                    state={"credential_identity": rows[0]["credential_identity"]}) if rows else None
        return {"result": True, "exists": bool(rows), "item": item}

    def run(sql, *args):
        writes.append(sql)
        rows[:] = [ROW]
        return {"result": True}

    monkeypatch.setattr(api, "credential_info", info)
    monkeypatch.setattr(api, "_run", run)
    monkeypatch.setattr(state, "__opts__", {}, raising=False)
    monkeypatch.setattr(state, "__salt__", {
        "win_mssql_backup." + key: getattr(api, key, None)
        for key in ("credential_info", "s3_credential_plan", "create_s3_credential")
    }, raising=False)
    return rows, writes


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("name,profile", [(NAME + "2", "lab"), (NAME, "missing")])
def test_invalid_target(lab, existing, name, profile):
    if existing:
        lab[0].append(ROW)
    assert state.credential_present(name, profile)["result"] is False
    assert not lab[1]


@pytest.mark.parametrize("field", ["name", "credential_identity"])
def test_wrong_metadata(lab, field):
    lab[0].append({**ROW, field: "other"})
    assert not state.credential_present(NAME, "lab")["result"] and not lab[1]


def test_unsupported(lab, monkeypatch):
    monkeypatch.setattr(api, "capabilities", lambda *_: {"result": True, "s3_backup_supported": False})
    state.__opts__["test"] = True
    assert state.credential_present(NAME, "lab")["result"] is False
    assert not lab[1]


def test_lifecycle(lab):
    state.__opts__["test"] = True
    assert state.credential_present(NAME, "lab")["result"] is None and not lab[1]
    state.__opts__["test"] = False
    result = state.credential_present(NAME, "lab")
    assert result["result"] and result["changes"] == CREATE
    assert not state.credential_present(NAME, "lab")["changes"] and len(lab[1]) == 1
    assert not api.rotate_s3_credential("lab", NAME, confirm=1)["result"]
    assert not api.rotate_s3_credential("lab", NAME + "2", confirm=True)["result"]
    assert len(lab[1]) == 1
    rotated = api.rotate_s3_credential("lab", NAME, confirm=True)
    assert rotated["result"] and lab[1][-1].startswith("ALTER CREDENTIAL")
    assert SECRET not in str((result, rotated))


@pytest.mark.parametrize("race", [True, False])
def test_provider_readback(lab, race):
    def create(*args, **kwargs):
        if race:
            lab[0].append(ROW)
        return _operation.outcome("noop" if race else "applied", "created", {} if race else CREATE,
                                  credential_name=NAME)

    state.__salt__["win_mssql_backup.create_s3_credential"] = create
    result = state.credential_present(NAME, "lab")
    assert result["result"] is race and not result["changes"]


def test_redaction(lab, monkeypatch, caplog):
    def fail(sql, *args):
        raise ValueError(sql)

    monkeypatch.setattr(api, "_run", fail)
    result = api.create_s3_credential("lab", confirm=True)
    assert result["status"] == "uncertain" and not result["changes"]
    assert not result["result"] and SECRET not in str(result) + caplog.text


def test_timeout_before_cursor(monkeypatch):
    class Cursor:
        __slots__ = ()
        rowcount = -1

        def execute(self, sql):
            pass

        def nextset(self):
            return False

        def close(self):
            pass

    class Connection:
        timeout = 0

        def cursor(self):
            assert self.timeout == 5
            return Cursor()

        def close(self):
            pass

    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    monkeypatch.setattr(api, "connect", lambda *_: Connection())
    assert api._run("SELECT 1", timeout=5)["result"]


def test_credential_outcomes(lab):
    plan = api.s3_credential_plan("lab", NAME)
    assert plan["status"] == "planned" and plan["plan"] == CREATE and not plan["changes"]
    assert api.create_s3_credential("lab", name=NAME, test=True) == plan
    assert not lab[1]
    result = api.create_s3_credential("lab", name=NAME, confirm=True)
    assert result["status"] == "applied" and result["changes"] == CREATE
    assert api.s3_credential_plan("lab", NAME)["status"] == "noop"
    rotate = api.rotate_s3_credential("lab", NAME, test=True)
    assert rotate["plan"] == {"action": "rotate_secret"} and len(lab[1]) == 1
    assert SECRET not in repr((plan, rotate, result))
