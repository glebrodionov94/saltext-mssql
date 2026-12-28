"""Offline one-shot Database Mail contracts."""

from unittest.mock import patch

import pytest

from saltext.mssql.modules import win_mssql_database_mail_mod as api


PROFILE = "Ops' Team"
ADDRESS = "private+probe@example.org"


@pytest.fixture
def provider():
    with patch.object(api, "__pillar__", {}, create=True), patch.object(api, "connect") as connect, \
            patch.object(api._mail, "capabilities", return_value=dict(enabled=True, broker=True)) as caps:
        cursor = connect.return_value.cursor.return_value
        answers = [[(PROFILE, 2)], [("STARTED",)], [(0, 42)]]
        cursor.fetchmany.side_effect = answers
        cursor.nextset.return_value = False
        yield connect, caps, cursor, answers


def test_preview(provider):
    connect, _, cursor, _ = provider
    result = api.send_test(PROFILE, ADDRESS, instance_name="ERP", confirm=True, test=True)
    assert result["result"] is True and result["status"] == "planned" and not result["changes"] and ADDRESS not in repr(result)
    connect.assert_called_once_with("ERP", {}, 15, "msdb")
    lookup, status = cursor.execute.call_args_list
    sql, params = lookup.args
    assert params == (PROFILE,) and PROFILE not in sql
    assert all(word in sql for word in ("sysmail_profileaccount", "ExternalMailQueue",
                                        "InternalMailQueue", "is_receive_enabled", "is_enqueue_enabled"))
    assert "sysmail_help_status_sp" in status.args[0]
    assert "sp_send_dbmail" not in repr(cursor.execute.call_args_list)
    connect.return_value.close.assert_called_once_with()


@pytest.mark.parametrize("override", [
    {}, {"confirm": 1}, {"confirm": "True"}, {"test": 1}, {"test": True, "confirm": None},
    *({"test": True, "recipient": v} for v in (
        None, [ADDRESS], "", "a@b", "a@@b.org", "a..b@example.org", "a@-example.org",
        "a@b.org;c@d.org", "a@b.org,c@d.org", "A <a@b.org>", ADDRESS + "\n", "a" * 65 + "@b.org",
    )),
    *({"confirm": True, "profile_name": v} for v in (None, "", " Ops", "a" * 129)),
])
def test_invalid_before_connection(provider, override):
    result = api.send_test(**dict(dict(profile_name=PROFILE, recipient=ADDRESS), **override))
    provider[0].assert_not_called()
    assert result["result"] is False and ADDRESS not in repr(result)


@pytest.mark.parametrize("key", ["enabled", "broker"])
def test_disabled(provider, key):
    _, caps, cursor, _ = provider
    caps.return_value[key] = False
    assert api.send_test(PROFILE, ADDRESS, confirm=True)["result"] is False
    cursor.execute.assert_not_called()


@pytest.mark.parametrize("index,rows", [
    (0, []), (0, [(PROFILE.lower(), 2)]), (0, [(PROFILE, 1)]), (0, [(PROFILE, 2)] * 2),
    (1, [("STOPPED",)]), (1, []), (1, RuntimeError(ADDRESS)),
])
def test_not_ready(provider, index, rows):
    _, _, cursor, answers = provider
    answers[index] = rows
    result = api.send_test(PROFILE, ADDRESS, confirm=True)
    assert result["result"] is False and ADDRESS not in repr(result)
    assert "sp_send_dbmail" not in repr(cursor.execute.call_args_list)


def test_queues_once(provider):
    connect, _, cursor, _ = provider
    result = api.send_test(PROFILE, ADDRESS, confirm=True)
    assert result["result"] is True and result["mailitem_id"] == 42
    assert result["status"] == "accepted" and not result["changes"]
    assert "queued" in result["comment"].lower() and ADDRESS not in repr(result)
    connect.assert_called_once_with("MSSQLSERVER", {}, 15, "msdb")
    assert cursor.execute.call_count == 3
    sql, params = cursor.execute.call_args.args
    assert sql.count("sp_send_dbmail") == 1 and "@mailitem_id" in sql
    assert PROFILE not in sql and ADDRESS not in sql and params == (PROFILE, ADDRESS)
    assert "@subject" in sql and "@body" in sql and "@query" not in sql


@pytest.mark.parametrize("reply", [[], [(0, None)], [(0, True)], [(0, 0)], [(1, 42)],
                                   [(0, 42)] * 2, RuntimeError(ADDRESS + " hidden"), "timeout"])
def test_unknown_no_replay(provider, reply):
    connect, _, cursor, answers = provider
    if reply == "timeout":
        cursor.execute.side_effect = [None, None, TimeoutError(ADDRESS + " hidden")]
    else:
        answers[2] = reply
    result = api.send_test(PROFILE, ADDRESS, confirm=True)
    assert result["result"] is False and result["status"] == "uncertain" and "unknown" in result["error"]["message"]
    assert ADDRESS not in repr(result) and "hidden" not in repr(result)
    assert cursor.execute.call_count == 3 and connect.call_count == 1
    connect.return_value.close.assert_called_once_with()
