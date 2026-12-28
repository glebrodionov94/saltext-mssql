"""Offline Database Mail inventory contracts."""

from unittest.mock import patch

import pytest

from saltext.mssql.modules import win_mssql_database_mail_mod as api
from saltext.mssql.utils import _database_mail as mail


@pytest.fixture
def catalog():
    caps = dict(major=16, engine=3, is_admin=1, enabled=0, broker=1, provider=12)
    account = dict(account_id=7, name="Ops", email_address="ops@example.org",
                   display_name="Ops", replyto_address=None, description=None,
                   servername="smtp.example.org", port=587, enable_ssl=1,
                   use_default_credentials=0, username="hidden")
    profile = dict(profile_id=3, name="Alerts", description="")
    link = dict(account_id=7, profile_id=3, sequence_number=2)
    grant = dict(profile_id=3, principal_id=0, is_default=1, principal_name="public")
    answers = [{"columns": list(row), "rows": [row]}
               for row in (caps, account, profile, link, grant)]
    with patch.object(api, "__pillar__", {}, create=True), patch.object(api, "connect") as connect, \
            patch.object(mail, "execute_query", side_effect=answers) as query:
        yield answers, connect, query


def test_bulk_inventory(catalog):
    data, connect, query = catalog
    for i in range(8, 108):
        data[1]["rows"].append(dict(data[1]["rows"][0], name=str(i), account_id=i,
                                    use_default_credentials=1, username=None, enable_ssl=0))
    data[2]["rows"].append(dict(profile_id=4, name="Unused", description=None))
    data[4]["rows"].append(dict(profile_id=3, principal_id=9, principal_name="hidden", is_default=0))
    for answer in data:
        answer["rows"][0].update(password="hidden", message="hidden")
    result = api.list(instance_name="ERP")
    connect.assert_called_once_with("ERP", {}, 10, "msdb")
    connect.return_value.close.assert_called_once_with()
    assert query.call_count == 5
    assert [call.args[1] for call in query.call_args_list[1:]] == [
        f"EXEC dbo.sysmail_help_{kind}_sp" for kind in
        ("account", "profile", "profileaccount", "principalprofile")]
    assert result["result"] is True and result["enabled"] is False and result["broker"] is True
    assert "hidden" not in repr(result)
    assert len(result["items"]) == 1
    assert result["items"][0]["id"] == dict(name="Ops", profile_name="Alerts")
    assert result["items"][0]["scope"] == dict(instance_name="ERP")
    assert result["items"][0]["settings"] is None
    result = result["relationships"]
    assert len(result["accounts"]) == 101
    first, last = result["accounts"][0], result["accounts"][-1]
    assert first["settings"] is None and first["external_credentials"] is True
    assert last["settings"]["tcp_port"] == 587
    assert result["profiles"][0]["settings"] == {"profile_description": ""}
    assert first["port"] == 587 and first["enable_ssl"] is True
    assert first["username_present"] is True and last["username_present"] is False
    assert last["use_default_credentials"] is True
    assert result["links"] == [dict(account_id=7, profile_id=3, sequence_number=2)]
    assert result["profiles"][0]["public_default"] is True
    assert result["profiles"][1]["granted"] is False
    assert result["grants"] == [dict(profile_id=3, principal_id=0, is_default=True),
                                dict(profile_id=3, principal_id=9, is_default=False)]


def test_empty_inventory(catalog):
    answers, _, query = catalog
    for answer in answers[1:]:
        answer["rows"].clear()
    assert api.list() == dict(result=True, enabled=False, broker=True, items=[],
                              relationships=dict(accounts=[], profiles=[], links=[], grants=[]))
    assert query.call_count == 5


@pytest.mark.parametrize("index,field,value", [
    (0, "is_admin", 0), (0, "enabled", None), (1, "enable_ssl", "hidden"),
    (1, "port", None), (2, "name", None), (3, "account_id", 99), (3, "profile_id", 8),
    (3, "sequence_number", None), (4, "principal_id", "hidden"), (4, "profile_id", 8),
    (4, "is_default", None),
])
def test_incomplete_metadata(catalog, index, field, value):
    answers, _, _ = catalog
    answers[index]["rows"][0][field] = value
    result = api.list()
    assert result["result"] is False and set(result) == {"result", "error"}
    assert "hidden" not in repr(result)


@pytest.mark.parametrize("index", [1, 2, 3, 4])
def test_duplicate_metadata(catalog, index):
    answers, _, _ = catalog
    answers[index]["rows"] *= 2
    assert api.list()["result"] is False


def test_provider_error(catalog):
    _, connect, query = catalog
    query.side_effect = mail.MailError("hidden")
    result = api.list()
    assert result["result"] is False and set(result) == {"result", "error"}
    assert "hidden" not in repr(result)
    connect.return_value.close.assert_called_once_with()