"""Offline Database Mail authentication and access tests."""

import pytest

from saltext.mssql.modules import win_mssql_database_mail_mod as api
from saltext.mssql.states import win_mssql_database_mail_mod as state
from tests.unit.modules import test_win_mssql_database_mail as baseline

_CONFIG = baseline._CONFIG
_USER = "synthetic-user"
_AUTH = dict(username=_USER, password="synthetic-'marker")
_ACCOUNT = dict(baseline._ACCOUNT, username=_USER)
_PROFILE = baseline._PROFILE
_LINK = baseline._LINK


@pytest.fixture
def db(monkeypatch):
    fixture = baseline.DatabaseMailTests()
    fixture.setUp()

    def query(conn, sql):
        data = fixture.query(conn, sql)
        if "help_principalprofile" in sql and not getattr(fixture, "missing_columns", False):
            data["columns"].extend(["principal_id", "principal_name", "is_default"])
        return data

    monkeypatch.setattr(baseline.mail, "execute_query", query)
    try:
        yield fixture
    finally:
        fixture.doCleanups()


def _private(response):
    assert all(value not in str(response) for value in _AUTH.values())


def test_authenticated_creation_and_repeat(db):
    db.opts["test"] = True
    db.data()
    preview = state.managed(**_CONFIG, **_AUTH)
    assert preview["result"] is None
    _private(preview)
    db.cursor.execute.assert_not_called()
    db.opts["test"] = False
    db.data()
    db.data(_ACCOUNT, _PROFILE, [_LINK])
    result = state.managed(**_CONFIG, **_AUTH)
    assert result["result"] is True
    assert result["changes"] == preview["changes"]
    _private(result)
    sql, params = db.commands()[0]
    _private(sql)
    for key, value in _AUTH.items():
        assert f"@{key} = ?" in sql and value in params
    db.data(_ACCOUNT, _PROFILE, [_LINK])
    repeat = state.managed(**_CONFIG, **_AUTH)
    assert repeat["result"] is True and not repeat["changes"]
    assert len(db.commands()) == 3
    db.conn.commit.assert_called_once()


@pytest.mark.parametrize("port", [25, 587])
def test_rotation_is_explicit_and_verifies_identity(db, port):
    args = dict(_CONFIG, **_AUTH, tcp_port=port, update_password=True)
    db.data(_ACCOUNT, _PROFILE, [_LINK])
    preview = api.manage(**args, test=True)
    assert preview["result"] is None and preview["changes"]["password_updated"]
    db.cursor.execute.assert_not_called()
    db.data(_ACCOUNT, _PROFILE, [_LINK])
    db.data(dict(_ACCOUNT, port=port), _PROFILE, [_LINK])
    applied = api.manage(**args, confirm=True)
    assert applied["result"] is True and applied["changes"] == preview["changes"]
    _private(applied)
    (sql, params), = db.commands()
    assert "update_account_sp" in sql and _AUTH["password"] in params
    _private(sql)
    db.data(_ACCOUNT, _PROFILE, [_LINK])
    db.data(dict(_ACCOUNT, port=port, username="other"), _PROFILE, [_LINK])
    assert api.manage(**args, confirm=True)["result"] is False
    db.conn.rollback.assert_called_once()


def test_provider_error_private(db, caplog):
    db.data()
    db.cursor.nextset.side_effect = RuntimeError(str(_AUTH))
    result = state.managed(**_CONFIG, **_AUTH)
    assert result["result"] is False and not result["changes"]
    _private(result)
    _private(caplog.text)
    db.conn.rollback.assert_called_once()


_PUBLIC = dict(profile_id=3, principal_id=0, principal_name="public", is_default=0)


@pytest.mark.parametrize("default", [False, True])
def test_public_access_preview_apply_repeat(db, default):
    args = dict(_CONFIG, public_profile=True, default_profile=default)
    grant = dict(_PUBLIC, is_default=int(default))
    db.existing()
    preview = api.manage(**args, test=True)
    assert preview["result"] is None
    db.cursor.execute.assert_not_called()
    db.existing()
    db.existing(grants=[grant])
    result = state.managed(**args)
    assert result["result"] is True and result["changes"] == preview["changes"]
    db.existing(grants=[grant])
    assert state.managed(**args)["changes"] == {}
    (sql, params), = db.commands()
    assert "add_principalprofile_sp" in sql and "public" in params


def test_public_default_cannot_replace_another(db):
    db.existing(grants=[dict(_PUBLIC, profile_id=4, is_default=1)])
    result = state.managed(**_CONFIG, public_profile=True, default_profile=True)
    assert result["result"] is False and not db.commands()


def test_public_grant_does_not_authorize_other_principals(db):
    db.existing(grants=[_PUBLIC, dict(_PUBLIC, principal_id=9, principal_name="other")])
    result = state.managed(**_CONFIG, public_profile=True, tcp_port=587)
    assert result["result"] is False and not db.commands()


@pytest.mark.parametrize("options", [
    dict(username=_USER), dict(password=_AUTH["password"]), dict(update_password=True),
    dict(_AUTH, password=""), dict(_AUTH, password="x" * 129), dict(_AUTH, username=" "),
    dict(_AUTH, update_password=1), dict(_AUTH, use_default_credentials=True),
    dict(_AUTH, enable_ssl=False), dict(public_profile=1), dict(default_profile=True),
])
def test_invalid_options(db, options):
    db.data()
    result = state.managed(**_CONFIG, **options)
    assert result["result"] is False and not db.commands()
    _private(result)


@pytest.mark.parametrize("account,links,grants", [
    (dict(_ACCOUNT, username="different"), [_LINK], []),
    (baseline._ACCOUNT, [_LINK], []),
    (dict(_ACCOUNT, servername="different"), [_LINK], []),
    (_ACCOUNT, [], []),
    (_ACCOUNT, [_LINK, dict(_LINK, profile_id=4)], []),
    (_ACCOUNT, [_LINK, dict(_LINK, account_id=4)], []),
    (_ACCOUNT, [_LINK], [_PUBLIC]),
])
def test_rotation_never_adopts_accounts(db, account, links, grants):
    db.data(account, _PROFILE, links, grants)
    result = state.managed(**_CONFIG, **_AUTH, update_password=True)
    assert result["result"] is False and not db.commands()
    _private(result)


def test_public_create_with_auth_and_grant_readback(db):
    args = dict(_CONFIG, **_AUTH, public_profile=True, default_profile=True)
    db.data()
    db.answers.append(("help_principalprofile", []))
    db.data(_ACCOUNT, _PROFILE, [_LINK], [dict(_PUBLIC, is_default=1)])
    result = state.managed(**args)
    assert result["result"] is True
    _private(result)
    db.data(_ACCOUNT, _PROFILE, [_LINK], [dict(_PUBLIC, is_default=1)])
    repeat = state.managed(**args)
    assert repeat["result"] is True and not repeat["changes"]
    assert len(db.commands()) == 4


def test_default_promotion_rolls_back_if_grant_unchanged(db):
    db.existing(grants=[_PUBLIC])
    db.existing(grants=[_PUBLIC])
    result = state.managed(**_CONFIG, public_profile=True, default_profile=True)
    assert result["result"] is False and not result["changes"]
    assert "update_principalprofile_sp" in db.commands()[0][0]
    db.conn.rollback.assert_called_once()


def test_no_write_on_auth_drift_without_rotation(db):
    db.data(_ACCOUNT, _PROFILE, [_LINK])
    result = state.managed(**_CONFIG, **_AUTH, tcp_port=587)
    assert result["result"] is False and not db.commands()


def test_missing_principal_columns_cannot_authorize_access(db):
    db.missing_columns = True
    db.existing()
    result = api.manage(**_CONFIG, public_profile=True, test=True)
    assert result["result"] is False
    db.cursor.execute.assert_not_called()
