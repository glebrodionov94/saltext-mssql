"""Offline Database Mail history contracts."""

from unittest.mock import patch

import pytest

from saltext.mssql.modules import win_mssql_database_mail_mod as api
from saltext.mssql.utils import _database_mail as mail


@pytest.fixture
def reader():
    caps = dict(major=16, engine=3, is_admin=1, enabled=0, broker=1, provider=12)
    row = dict(mailitem_id=8, profile_id=2, sent_account_id=None, sent_status="unsent",
               send_request_date="2026-01-02T03:04:05", sent_date=None)
    data = {"columns": list(row), "rows": [row]}
    answers = [{"columns": list(caps), "rows": [caps]}, data]
    with patch.object(api, "__pillar__", {}, create=True), patch.object(api, "connect") as connect, \
            patch.object(mail, "execute_query", side_effect=answers) as query:
        yield caps, data, connect, query


def test_history(reader):
    _, data, connect, query = reader
    row = data["rows"][0]
    expected = row.copy()
    row.update(subject="private", recipients="private", body="private")
    assert api.history() == dict(result=True, visibility="all", items=[expected], truncated=False)
    connect.assert_called_once_with("MSSQLSERVER", {}, 10, "msdb")
    connect.return_value.close.assert_called_once()
    assert query.call_count == 2
    _, sql, params = query.call_args.args
    assert params == (101, -24)
    sql = " ".join(sql.lower().split())
    assert "select top (?) mailitem_id, profile_id, sent_account_id, sent_status, " \
           "send_request_date, sent_date from dbo.sysmail_allitems" in sql
    assert "send_request_date between dateadd(hour, ?, getdate()) and getdate()" in sql
    assert "order by send_request_date desc, mailitem_id desc" in sql
    for forbidden in ("*", "recipient", "subject", "body", "attachment", "message", "event_log"):
        assert forbidden not in sql


@pytest.mark.parametrize("status", ["failed", "sent", "retrying", "unsent"])
def test_filter_and_truncation(reader, status):
    _, data, connect, query = reader
    row = data["rows"][0]
    row.update(sent_status=status, sent_account_id=9, sent_date="2026-01-02T03:04:06")
    data["rows"].append(dict(row, mailitem_id=7))
    result = api.history("ERP", 168, 1, status)
    assert result == dict(result=True, visibility="all", items=[row], truncated=True)
    connect.assert_called_once_with("ERP", {}, 10, "msdb")
    assert query.call_count == 2
    _, sql, params = query.call_args.args
    assert "AND sent_status = ? ORDER BY" in sql
    assert params == (2, -168, status)


@pytest.mark.parametrize("kwargs", [
    {"instance_name": "host;private"}, {"hours": 0}, {"hours": 169}, {"hours": True},
    {"hours": 1.5}, {"limit": "1"}, {"limit": False}, {"limit": 0}, {"limit": 501},
    {"status": []}, {"status": ""}, {"status": "sent' OR 'private"},
])
def test_invalid_before_connection(reader, kwargs):
    _, _, connect, query = reader
    failure(api.history(**kwargs))
    connect.assert_not_called()
    query.assert_not_called()


def failure(result):
    assert set(result) == {"result", "error"}
    assert result["result"] is False and result["error"]
    assert "private" not in str(result)


@pytest.mark.parametrize("admin", [None, 0])
def test_visibility(reader, admin):
    caps, _, _, query = reader
    caps["is_admin"] = admin
    failure(api.history())
    assert query.call_count == 1


def test_empty(reader):
    _, data, _, _ = reader
    data["rows"].clear()
    assert api.history(hours=1, limit=500) == dict(
        result=True, visibility="all", items=[], truncated=False
    )


def test_denied(reader):
    _, _, connect, query = reader
    query.side_effect = mail.MailError("private")
    failure(api.history())
    connect.return_value.close.assert_called_once()


@pytest.mark.parametrize("bad", [
    {"mailitem_id": True}, {"mailitem_id": 0}, {"profile_id": "private"},
    {"sent_account_id": -3}, {"sent_status": "private"}, {"send_request_date": None},
    {"sent_date": "private"}, {"send_request_date": "2026-01-02T03:04:05private"},
    {"mailitem_id": 8},
])
def test_no_partial_data(reader, bad):
    _, data, _, _ = reader
    data["rows"].append(dict(data["rows"][0], **{"mailitem_id": 7, **bad}))
    failure(api.history())


def test_missing_schema_not_empty(reader):
    _, data, _, _ = reader
    data.update(columns=[], rows=[])
    failure(api.history())


def test_filter_mismatch(reader):
    failure(api.history(status="failed"))
