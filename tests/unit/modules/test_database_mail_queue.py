"""Offline Database Mail queue contracts."""

from unittest.mock import patch

import pytest

from saltext.mssql.modules import win_mssql_database_mail_mod as api
from saltext.mssql.utils import _database_mail as mail


@pytest.fixture
def catalog():
    caps = dict(major=15, engine=3, is_admin=1, enabled=1, broker=1, provider=12)
    status = {"Status": "STARTED"}
    queues = [dict(queue_type="status", length=0, state="INACTIVE"),
              dict(queue_type="mail", length=37, state="RECEIVES_OCCURRING")]
    answers = [{"columns": list(rows[0]), "rows": rows} for rows in ([caps], [status], queues)]
    with patch.object(api, "__pillar__", {}, create=True), patch.object(api, "connect") as connect, \
            patch.object(mail, "execute_query", side_effect=answers) as query:
        yield answers, connect, query


def test_read_only_bulk_queue(catalog):
    answers, connect, query = catalog
    for answer in answers:
        answer["rows"][0].update(recipients="hidden", body="hidden")
    assert api.queue(instance_name="ERP") == {
        "result": True, "enabled": True, "broker": True, "status": "STARTED",
        "queues": {"mail": {"length": 37, "state": "RECEIVES_OCCURRING"},
                   "status": {"length": 0, "state": "INACTIVE"}},
    }
    connect.assert_called_once_with("ERP", {}, 10, "msdb")
    connect.return_value.close.assert_called_once_with()
    connect.return_value.commit.assert_not_called()
    assert query.call_count == 3
    assert [call.args[1] for call in query.call_args_list[1:]] == [
        "EXEC dbo.sysmail_help_status_sp", "SET NOCOUNT ON; EXEC dbo.sysmail_help_queue_sp"]


@pytest.mark.parametrize("enabled,broker", [(False, True), (True, False), (False, False)])
def test_disabled_is_not_an_empty_queue(catalog, enabled, broker):
    answers, connect, query = catalog
    answers[0]["rows"][0].update(enabled=enabled, broker=broker)
    assert api.queue() == dict(result=True, enabled=enabled, broker=broker, status=None, queues=None)
    connect.assert_called_once_with("MSSQLSERVER", {}, 10, "msdb")
    assert query.call_count == 1


def test_stopped_with_backlog(catalog):
    answers, _, _ = catalog
    answers[1]["rows"][0]["Status"] = "STOPPED"
    answers[2]["rows"][1]["state"] = "NOTIFIED"
    result = api.queue()
    assert result["status"] == "STOPPED"
    assert result["queues"]["mail"] == dict(length=37, state="NOTIFIED")


@pytest.mark.parametrize("index,field,value", [
    (0, "is_admin", 0), (0, "enabled", None), (0, "provider", None),
    (1, "Status", "hidden"), (2, "queue_type", "mail"), (2, "queue_type", "hidden"),
    (2, "length", -1), (2, "length", True), (2, "length", None), (2, "state", "hidden"),
])
def test_invalid_metadata(catalog, index, field, value):
    answers, _, _ = catalog
    answers[index]["rows"][0][field] = value
    result = api.queue()
    assert result["result"] is False and set(result) == {"result", "error"}
    assert "hidden" not in repr(result)


@pytest.mark.parametrize("index", [1, 2])
def test_incomplete(catalog, index):
    answers, _, _ = catalog
    answers[index]["rows"].pop()
    assert api.queue()["result"] is False


def test_provider_error_is_redacted(catalog):
    answers, connect, query = catalog
    query.side_effect = [*answers[:2], RuntimeError("hidden")]
    result = api.queue()
    assert result["result"] is False and set(result) == {"result", "error"}
    assert "hidden" not in repr(result)
    connect.return_value.close.assert_called_once_with()
