"""Identity catalog checks using a recording local session, never live ODBC."""

from importlib import import_module
from unittest.mock import Mock

import pytest

from saltext.mssql.utils import _connection, _sql


SID = "0x00112233445566778899AABBCCDDEEFF"


@pytest.fixture
def catalog(monkeypatch):
    session = Mock()
    session.rows = []
    session.reads = []

    def select(conn, sql, params=()):
        assert conn is session
        session.reads.append((sql, params))
        return {"rows": session.rows}

    session.open = Mock(return_value=session)
    monkeypatch.setattr(_connection, "connect", session.open)
    monkeypatch.setattr(_sql, "execute_query", select)
    return session


def api(monkeypatch):
    module = import_module("saltext.mssql.modules.win_mssql_identity_mod")
    monkeypatch.setattr(module, "__pillar__", {}, raising=False)
    return module


@pytest.mark.parametrize("kind, code, relation", [("certificate", "C", "certificates"),
                                                   ("asymmetric_key", "K", "asymmetric_keys")])
@pytest.mark.parametrize("database", [None, "Lab"])
def test_signing_principal_by_sid(monkeypatch, catalog, kind, code, relation, database):
    name = "signer']"
    catalog.rows = [dict(name=name, type=code, sid=SID, source="Signing", default_language=None,
                         db=database or "master", major=15, edition=2, principal_id=300)]
    result = api(monkeypatch).principal_info(name, database=database, expected_type=kind,
                                             expected_sid=SID.lower(), expected_source="Signing")
    assert result["result"] is True
    assert result["exists"] is True
    assert result["item"] == {"id": {"name": name}, "scope": {"instance_name": "MSSQLSERVER", **({"database": database} if database else {})},
                              "settings": None, "state": dict(type=kind, sid=SID, source="Signing", default_language=None)}
    [(sql, params)] = catalog.reads
    assert name not in sql and params == (name,)
    assert "sys." + relation in sql and ".sid = p.sid" in sql
    assert ("sys.database_principals" if database else "sys.server_principals") in sql
    catalog.open.assert_called_once_with("MSSQLSERVER", {}, 5, database or "master")
    catalog.close.assert_called_once_with()
    catalog.cursor.assert_not_called()


def login(**kwargs):
    row = dict(name="app]login", type="S", sid=SID, source=None, default_language="us_english",
               db="master", major=15, edition=2, principal_id=300)
    return {**row, **kwargs}


@pytest.mark.parametrize("metadata, expected", [
    ({"type": "C"}, {}), ({"type": "K"}, {}), ({"type": "R"}, {}),
    ({"type": "K", "source": "Signing"}, {"expected_source": "Other"}),
    ({"name": "APP]login"}, {}), ({"sid": None}, {}), ({"sid": "0xff"}, {"expected_sid": SID}),
    ({"db": "Other"}, {}), ({"major": 13}, {}), ({"edition": 5}, {}),
    ({}, {"expected_language": "Deutsch"}), ({}, {"expected_type": "windows"}),
])
def test_catalog_mismatch_fails_closed(monkeypatch, catalog, metadata, expected):
    catalog.rows = [login(**metadata)]
    result = api(monkeypatch).principal_info("app]login", **expected)
    assert result["result"] is False and "item" not in result and "exists" not in result
    catalog.cursor.assert_not_called()


def test_login_language_and_sid(monkeypatch, catalog):
    catalog.rows = [login()]
    result = api(monkeypatch).principal_info("app]login", expected_type="sql",
                                             expected_sid=SID, expected_language="us_english")
    assert result["item"]["state"]["sid"] == SID
    assert result["item"]["state"]["default_language"] == "us_english"
    catalog.cursor.assert_not_called()


def test_driver_failure_is_sanitized(monkeypatch, catalog, caplog):
    catalog.open.side_effect = RuntimeError("credential-sentinel")
    result = api(monkeypatch).principal_info("app]login")
    assert not result["result"] and "credential-sentinel" not in str(result) + caplog.text


@pytest.mark.parametrize("name, database, allowed, scope", [
    (None, None, 1, "server"), (None, None, 0, "server"),
    ("reader", None, 0, "login"), ("reader", None, 1, "login"),
    ("reader", "Lab", 0, "user"), ("reader", "Lab", 1, "user"),
])
def test_impersonation_read_only(monkeypatch, catalog, name, database, allowed, scope):
    catalog.rows = [login(db=database or "master", name=name, allowed=allowed)]
    result = api(monkeypatch).impersonation_info(name=name, database=database)
    assert result == {"result": True, "scope": scope, "allowed": bool(allowed)}
    [(sql, params)] = catalog.reads
    sql = sql.upper()
    assert sql.strip().startswith("SELECT") and "HAS_PERMS_BY_NAME" in sql
    assert not any(word in sql for word in ("EXEC", "GRANT", "DENY", "REVOKE", "ALTER"))
    if name:
        assert params == (name,) and name.upper() not in sql
        assert f"'{scope.upper()}', 'IMPERSONATE'" in sql
        assert "IMPERSONATE ANY LOGIN" not in sql and "CONTROL" not in sql
    else:
        assert "'IMPERSONATE ANY LOGIN'" in sql
    catalog.cursor.assert_not_called()


@pytest.mark.parametrize("rows", [[], [login(allowed=None)], [login(allowed=1, type="G")],
                                  [login(allowed=1, type="C")], [login(allowed=1, name="other")],
                                  [login(allowed=1)] * 2])
def test_impersonation_indeterminate(monkeypatch, catalog, rows):
    catalog.rows = rows
    result = api(monkeypatch).impersonation_info(name="app]login")
    assert result["result"] is False and "allowed" not in result
    catalog.cursor.assert_not_called()


@pytest.mark.parametrize("args", [{"database": "Lab"}, {"name": ""}, {"name": "x" * 129}])
def test_impersonation_invalid_target(monkeypatch, catalog, args):
    assert api(monkeypatch).impersonation_info(**args)["result"] is False
    assert not catalog.reads


def language(monkeypatch, **options):
    args = {"name": "app]login", "language": "Deutsch", "expected_sid": SID}
    return api(monkeypatch).manage_language(**{**args, **options})


def editable(**overrides):
    return login(**{"requested": "Deutsch", "can_alter": 1,
                    "create_date": "2025-01-02 03:04:05.000", **overrides})


def test_language_preview_apply_repeat(monkeypatch, catalog):
    catalog.rows = [editable()]
    change = {"default_language": {"old": "us_english", "new": "Deutsch"}}
    assert language(monkeypatch) == {"result": True, "changes": {}, "comment": "Login language would change",
                                     "status": "planned", "plan": change}
    catalog.cursor.assert_not_called()
    writer = catalog.cursor.return_value
    writer.nextset.return_value = False

    def apply(sql, params):
        assert "IF NOT EXISTS" in sql and "THROW" in sql
        assert "p.sid =" in sql and "p.principal_id =" in sql and "p.type = 'S'" in sql
        assert "ALTER LOGIN [app]]login] WITH DEFAULT_LANGUAGE = [Deutsch]" in sql
        assert SID in params and 300 in params and "us_english" in params
        catalog.rows = [editable(default_language="Deutsch")]

    writer.execute.side_effect = apply
    result = language(monkeypatch, test=False, confirm=True)
    assert result == {"result": True, "changes": change, "comment": "Login language verified",
                      "status": "applied"}
    assert len(catalog.reads) == 3
    assert language(monkeypatch, test=False, confirm=True)["changes"] == {}
    writer.execute.assert_called_once()
    writer.nextset.assert_called_once()
    writer.close.assert_called_once()


@pytest.mark.parametrize("options", [
    {"test": "False"}, {"test": 0}, {"confirm": "True"}, {"confirm": 1}, {"confirm": False},
    {"expected_sid": None}, {"expected_sid": "0x01"}, {"expected_sid": "0x" + "Z" * 32},
    {"language": ""}, {"name": "##system##"},
])
def test_language_requires_consent_and_pin(monkeypatch, catalog, options):
    catalog.rows = [editable()]
    assert language(monkeypatch, **{"test": False, "confirm": True, **options})["result"] is False
    catalog.cursor.assert_not_called()
    catalog.open.assert_not_called()


@pytest.mark.parametrize("metadata", [
    {"type": "C"}, {"type": "K"}, {"type": "U"}, {"type": "G"}, {"principal_id": 1},
    {"name": "APP]login"}, {"sid": "0x" + "11" * 16}, {"requested": None},
    {"requested": "french"}, {"can_alter": 0}, {"default_language": None}, {"edition": 8},
])
def test_language_rejects_unsupported_before_ddl(monkeypatch, catalog, metadata):
    catalog.rows = [editable(**metadata)]
    result = language(monkeypatch, test=False, confirm=True)
    assert result["result"] is False
    catalog.cursor.assert_not_called()


@pytest.mark.parametrize("failure", ["ignored", "replaced", "deferred"])
def test_language_unverified_write_fails_without_replay(monkeypatch, catalog, failure):
    catalog.rows = [editable()]
    writer = catalog.cursor.return_value
    writer.nextset.return_value = False
    if failure == "deferred":
        writer.nextset.side_effect = RuntimeError("credential-sentinel")
    if failure == "replaced":
        writer.execute.side_effect = lambda *_: catalog.rows[0].update(
            default_language="Deutsch", principal_id=400)
    result = language(monkeypatch, test=False, confirm=True)
    assert not result["result"] and "credential-sentinel" not in str(result)
    writer.execute.assert_called_once()
    writer.close.assert_called_once()


@pytest.mark.parametrize("created", [None, "", "2025-01-02 03:04:06.000"])
def test_language_creation_pin(monkeypatch, catalog, created):
    # A recreated login can reuse both the principal ID and the supplied SID.
    catalog.rows = [editable()]
    writer = catalog.cursor.return_value
    writer.nextset.return_value = False
    writer.execute.side_effect = lambda *_: catalog.rows[0].update(
        default_language="Deutsch", create_date=created)
    result = language(monkeypatch, test=False, confirm=True)
    assert result["result"] is False and result["changes"] == {} and "plan" not in result
    assert result["status"] == "uncertain" and result["error"]["stage"] in ("write", "readback")
    writer.execute.assert_called_once()
    sql, params = writer.execute.call_args.args
    assert "p.create_date" in sql and editable()["create_date"] in params
    assert len(catalog.reads) == 2
    assert all("p.create_date" in query for query, _ in catalog.reads)


@pytest.mark.parametrize("created", [None, "", 1])
def test_language_requires_creation_before_ddl(monkeypatch, catalog, created):
    catalog.rows = [editable(create_date=created)]
    catalog.cursor.return_value.nextset.return_value = False
    assert language(monkeypatch, test=False, confirm=True)["result"] is False
    catalog.cursor.assert_not_called()


@pytest.mark.parametrize("field", ["name", "language"])
def test_language_encoding_failure_is_sanitized(monkeypatch, catalog, field, caplog):
    result = language(monkeypatch, test=False, confirm=True, **{field: "sentinel\ud800"})
    assert result["result"] is False and "sentinel" not in str(result) + caplog.text
    catalog.open.assert_not_called()


@pytest.mark.parametrize("failure", ["execute", "nextset", "missing", "sid", "driver"])
def test_language_uncertain_write_requires_inspection(monkeypatch, catalog, failure, caplog):
    catalog.rows = [editable()]
    writer = catalog.cursor.return_value
    writer.nextset.return_value = False
    error = RuntimeError("credential-sentinel")
    if failure in ("execute", "nextset"):
        getattr(writer, failure).side_effect = error
    elif failure == "missing":
        writer.execute.side_effect = lambda *_: catalog.rows.clear()
    elif failure == "sid":
        writer.execute.side_effect = lambda *_: catalog.rows[0].update(
            default_language="Deutsch", sid="0x" + "11" * 16)
    else:
        reads = Mock(side_effect=[{"rows": catalog.rows}, error])
        monkeypatch.setattr(_sql, "execute_query", reads)
    result = language(monkeypatch, test=False, confirm=True)
    assert result["result"] is False and result["changes"] == {} and "plan" not in result
    assert result["status"] == "uncertain" and result["error"]["stage"] in ("write", "readback")
    assert "credential-sentinel" not in str(result) + caplog.text
    assert "inspect before retrying" in result["error"]["message"]
    writer.execute.assert_called_once()
    writer.close.assert_called_once()


def test_managed_language_round_trip(monkeypatch, catalog):
    catalog.rows = [editable()]
    module = api(monkeypatch)
    item = module.principal_info("app]login")["item"]
    assert item["settings"] == {"language": "us_english"}
    catalog.rows = [editable(requested="us_english")]
    result = module.manage_language(**item["id"], **item["scope"], expected_sid=SID, **item["settings"])
    assert result["status"] == "noop" and result["changes"] == {}
    catalog.cursor.assert_not_called()



def test_close_failure_after_language_verification(monkeypatch, catalog):
    catalog.rows = [editable()]
    catalog.close.side_effect = RuntimeError("credential-sentinel")
    writer = catalog.cursor.return_value
    writer.nextset.return_value = False
    writer.execute.side_effect = lambda *_: catalog.rows[0].update(default_language="Deutsch")
    result = language(monkeypatch, test=False, confirm=True)
    assert result["status"] == "partial" and result["result"] is False
    assert result["changes"] == {"default_language": {"old": "us_english", "new": "Deutsch"}}
    assert result["error"]["stage"] == "cleanup" and "credential-sentinel" not in repr(result)
    writer.execute.assert_called_once()
