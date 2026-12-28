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
        if "help_principalprofile" in sql and getattr(fixture, "missing_columns", False):
            data["columns"] = ["profile_id"]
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
    preview = state.managed(**baseline.config(**_AUTH))
    assert preview["result"] is None
    _private(preview)
    db.cursor.execute.assert_not_called()
    db.opts["test"] = False
    db.data()
    db.data(_ACCOUNT, _PROFILE, [_LINK])
    result = state.managed(**baseline.config(**_AUTH))
    assert result["result"] is True
    assert result["changes"] == preview["changes"]
    _private(result)
    sql, params = db.commands()[0]
    _private(sql)
    for key, value in _AUTH.items():
        assert f"@{key} = ?" in sql and value in params
    db.data(_ACCOUNT, _PROFILE, [_LINK])
    repeat = state.managed(**baseline.config(**_AUTH))
    assert repeat["result"] is True and not repeat["changes"]
    assert len(db.commands()) == 3
    db.conn.commit.assert_called_once()


@pytest.mark.parametrize("port", [25, 587])
def test_rotation_is_explicit_and_verifies_identity(db, port):
    args = baseline.config(**_AUTH, tcp_port=port, update_password=True)
    db.data(_ACCOUNT, _PROFILE, [_LINK])
    preview = api.manage(**args, test=True)
    assert preview["result"] is True and preview["status"] == "planned" and not preview["changes"]
    assert preview["plan"]["password_rotation"] == {"action": "rotate"}
    db.cursor.execute.assert_not_called()
    db.data(_ACCOUNT, _PROFILE, [_LINK])
    db.data(dict(_ACCOUNT, port=port), _PROFILE, [_LINK])
    applied = api.manage(**args, confirm=True)
    assert applied["result"] is True
    assert applied["changes"] == preview["plan"]
    assert applied["password_rotation"] == "submitted"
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
    result = state.managed(**baseline.config(**_AUTH))
    assert result["result"] is False and not result["changes"]
    _private(result)
    _private(caplog.text)
    db.conn.rollback.assert_called_once()


_PUBLIC = dict(profile_id=3, principal_id=0, principal_name="public", is_default=0)


@pytest.mark.parametrize("default", [False, True])
def test_public_access_preview_apply_repeat(db, default):
    args = baseline.config(public_profile=True, default_profile=default)
    grant = dict(_PUBLIC, is_default=int(default))
    db.existing()
    preview = api.manage(**args, test=True)
    assert preview["status"] == "planned" and preview["result"] is True
    db.cursor.execute.assert_not_called()
    db.existing()
    db.existing(grants=[grant])
    result = state.managed(**args)
    assert result["result"] is True and result["changes"] == preview["plan"]
    db.existing(grants=[grant])
    assert state.managed(**args)["changes"] == {}
    (sql, params), = db.commands()
    assert "add_principalprofile_sp" in sql and "public" in params


def test_public_default_cannot_replace_another(db):
    db.existing(grants=[dict(_PUBLIC, profile_id=4, is_default=1)])
    db.answers[1][1].append(dict(_PROFILE, profile_id=4, name="Other"))
    result = state.managed(**baseline.config(public_profile=True, default_profile=True))
    assert result["result"] is False and not db.commands()
    assert "another public default" in result["comment"]


def test_public_grant_does_not_authorize_other_principals(db):
    db.existing(grants=[_PUBLIC, dict(_PUBLIC, principal_id=9, principal_name="other")])
    result = state.managed(**baseline.config(public_profile=True, tcp_port=587))
    assert result["result"] is False and not db.commands()


@pytest.mark.parametrize("options", [
    dict(username=_USER), dict(password=_AUTH["password"]), dict(update_password=True),
    dict(_AUTH, password=""), dict(_AUTH, password="x" * 129), dict(_AUTH, username=" "),
    dict(_AUTH, update_password=1), dict(_AUTH, use_default_credentials=True),
    dict(_AUTH, enable_ssl=False), dict(public_profile=1), dict(default_profile=True),
])
def test_invalid_options(db, options):
    db.data()
    result = state.managed(**baseline.config(**options))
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
    result = state.managed(**baseline.config(**_AUTH, update_password=True))
    assert result["result"] is False and not db.commands()
    _private(result)


def test_public_create_with_auth_and_grant_readback(db):
    args = baseline.config(**_AUTH, public_profile=True, default_profile=True)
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
    result = state.managed(**baseline.config(public_profile=True, default_profile=True))
    assert result["result"] is False and not result["changes"]
    assert "update_principalprofile_sp" in db.commands()[0][0]
    db.conn.rollback.assert_called_once()


def test_no_write_on_auth_drift_without_rotation(db):
    db.data(_ACCOUNT, _PROFILE, [_LINK])
    result = state.managed(**baseline.config(**_AUTH, tcp_port=587))
    assert result["result"] is False and not db.commands()


def test_missing_principal_columns_cannot_authorize_access(db):
    db.missing_columns = True
    db.existing()
    result = api.manage(**baseline.config(public_profile=True), test=True)
    assert result["result"] is False
    db.cursor.execute.assert_not_called()


@pytest.mark.parametrize("default", [False, True])
def test_info_distinguishes_direct_grants_and_existing_sequence(db, default):
    db.caps["major"] = 15
    grants = [dict(_PUBLIC, is_default=default),
              dict(_PUBLIC, principal_id=9, principal_name="private-user", is_default=True)]
    db.data(_ACCOUNT, _PROFILE, [dict(_LINK, sequence_number=7)], grants)
    result = api.info("Ops", "Alerts")
    observed = result["item"]["state"]
    assert result["result"] is True
    assert observed["sequence_number"] == 7
    assert observed["public_profile"] is True and observed["default_profile"] is default
    assert observed["private_grants"] is True
    assert "private-user" not in str(result)
    _private(result)
    db.cursor.execute.assert_not_called()


def test_info_does_not_infer_public_access_from_private_default(db):
    db.data(_ACCOUNT, _PROFILE, [], [dict(_PUBLIC, principal_id=9, principal_name="other", is_default=True)])
    result = api.info("Ops", "Alerts")
    observed = result["item"]["state"]
    assert observed["granted"] and observed["private_grants"]
    assert observed["public_profile"] is observed["default_profile"] is False
    assert observed["sequence_number"] is None


def test_sql2019_authenticated_rotation_and_default_promotion_pin_existing_ids(db):
    db.caps["major"] = 15
    args = baseline.config(**_AUTH, public_profile=True, default_profile=True, enable_ssl=True)
    existing = (_ACCOUNT, _PROFILE, [dict(_LINK, sequence_number=4)])
    promoted = [dict(_PUBLIC, is_default=1)]
    db.opts["test"] = True
    db.data(*existing, [_PUBLIC])
    preview = state.managed(**args, update_password=True)
    assert preview["result"] is None
    _private(preview)
    db.cursor.execute.assert_not_called()
    db.opts["test"] = False
    db.data(*existing, [_PUBLIC])
    db.data(*existing, promoted)
    applied = state.managed(**args, update_password=True)
    assert applied["result"] is True
    assert applied["changes"] == preview["changes"]
    _private(applied)
    db.data(*existing, promoted)
    repeat = state.managed(**args)
    assert repeat["result"] is True and not repeat["changes"]
    (account_sql, account_params), (grant_sql, grant_params) = db.commands()
    assert "@account_id = ?" in account_sql and 7 in account_params
    assert "@account_name" not in account_sql
    assert "@profile_id = ?" in grant_sql and 3 in grant_params
    assert "@profile_name" not in grant_sql
    assert _AUTH["password"] in account_params
    _private((account_sql, grant_sql, grant_params))
    db.conn.commit.assert_called_once()


@pytest.mark.parametrize("link", [dict(_LINK, sequence_number=True), dict(_LINK, sequence_number=1.0)])
def test_invalid_sequence_never_authorizes_rotation(db, link):
    db.data(_ACCOUNT, _PROFILE, [link], [_PUBLIC])
    response = state.managed(**baseline.config(**_AUTH, public_profile=True, update_password=True))
    assert response["result"] is False and not db.commands()
    _private(response)


def test_unresolved_link_cannot_be_adopted_on_authenticated_create(db):
    db.data(links=[_LINK])
    db.answers.append(("help_principalprofile", []))
    result = api.manage(**baseline.config(**_AUTH, public_profile=True), test=True)
    assert result["result"] is False and not result["changes"]
    db.cursor.execute.assert_not_called()


def test_binding_drift_during_authenticated_rotation_rolls_back(db):
    db.data(_ACCOUNT, _PROFILE, [_LINK], [_PUBLIC])
    db.data(_ACCOUNT, _PROFILE, [dict(_LINK, sequence_number=2)], [_PUBLIC])
    response = state.managed(**baseline.config(**_AUTH, public_profile=True, update_password=True))
    assert response["result"] is False and not response["changes"]
    assert len(db.commands()) == 1
    db.conn.rollback.assert_called_once()
    db.conn.commit.assert_not_called()
    _private(response)


@pytest.mark.parametrize('field,value', [
    ('tcp_port', 0), ('enable_ssl', False), ('email_address', ''), ('logging_level', 'normal'),
    ('description', ''), ('profile_description', ''), ('use_default_credentials', False),
    ('mail_server_name', 'host'), ('reply_to_address', ''), ('display_name', 'ops'),
])
def test_absent_rejects_settings_before_connection(db, field, value):
    db.existing()
    result = api.manage('Ops', 'Alerts', ensure='absent', allow_drop=True, confirm=True,
                        settings={field: value})
    assert result['result'] is False
    db.connect.assert_not_called()


def test_pair_settings_roundtrip(db):
    for _ in range(3):
        db.data(dict(baseline._ACCOUNT, description='account'),
                dict(_PROFILE, description='profile'), [_LINK])
    settings = api.info('Ops', 'Alerts')['item']['settings']
    assert settings['profile_description'] == 'profile'
    assert settings['account_description'] == 'account'
    assert settings['tcp_port'] == 25 and 'logging_level' not in settings
    assert api.manage('Ops', 'Alerts', test=True, settings=settings)['status'] == 'noop'
    assert state.managed('Ops', 'Alerts', settings=settings)['result'] is True
    assert not db.commands()


def test_split_description_preserves_account_and_repeats(db):
    account = dict(baseline._ACCOUNT, description="account")
    profile = dict(_PROFILE, description="profile")
    db.data(account, _PROFILE, [_LINK])
    db.data(account, profile, [_LINK])
    db.data(account, profile, [_LINK])
    result = state.managed(**baseline.config(profile_description="profile"))
    assert result["result"] is True and set(result["changes"]) == {"profile"}
    repeat = state.managed(**baseline.config(profile_description="profile"))
    assert repeat["result"] is True and not repeat["changes"]
    (command,) = db.commands()
    assert "update_profile_sp" in command[0]


def test_description_ambiguity_is_invalid(db):
    assert api.manage(**baseline.config(description="both", account_description="a"), test=True)["result"] is False
    db.connect.assert_not_called()

@pytest.mark.parametrize("settings", [None, {}, [], {"tcp_port": None}, {"username": _USER},
                                      {"password": _AUTH["password"]}, {"unknown": False}])
def test_invalid_settings(db, settings):
    result = api.manage("Ops", "Alerts", settings=settings, test=True)
    assert result["status"] == "failed" and result["error"]["stage"] == "validate"
    _private(result)
    db.connect.assert_not_called()
