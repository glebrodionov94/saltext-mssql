"""Offline SQL Server Agent mail contracts."""

from unittest.mock import MagicMock

import pytest


@pytest.fixture
def agent(monkeypatch):
    from saltext.mssql.modules import win_mssql_agent_mail_mod as api

    conn = MagicMock()
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    monkeypatch.setattr(api, "connect", MagicMock(return_value=conn))
    monkeypatch.setattr(api._mail, "capabilities", lambda _: {"enabled": True, "broker": True})
    return api, conn


def row(enabled=0, profile=None, active=None, requested=7, canonical="Ops"):
    return dict(enabled=enabled, profile_name=profile, active_id=active,
                requested_id=requested, canonical=canonical)


def reads(api, monkeypatch, *rows, save=0):
    def result(data):
        return {"columns": list(data), "rows": [data]}

    replies = []
    for item in rows:
        replies.extend([result(item), result(dict(email_save_in_sent_folder=save,
                                                 email_profile="not database mail"))])
    query = MagicMock(side_effect=replies)
    monkeypatch.setattr(api._mail, "execute_query", query)
    return query


def test_info_uses_instance_registry_not_legacy_email_profile(agent, monkeypatch):
    api, conn = agent
    query = reads(api, monkeypatch, row(1, "Ops", 7, None, None))
    settings = dict(enabled=True, profile_name="Ops", save_in_sent_folder=False)
    assert api.info("DEV") == dict(result=True, exists=True, item=dict(
        id={}, scope=dict(instance_name="DEV"), settings=settings,
        state=dict(settings, profile_exists=True)))
    api.connect.assert_called_once_with("DEV", {}, 10, "msdb")
    sql = query.call_args_list[0].args[1]
    assert "xp_instance_regread" in sql and "UseDatabaseMail" in sql and "DatabaseMailProfile" in sql
    assert "sp_get_sqlagent_properties" in query.call_args.args[1]
    conn.cursor.assert_not_called()


def test_preview_write_verify_repeat(agent, monkeypatch):
    api, conn = agent
    cursor = conn.cursor.return_value
    cursor.nextset.return_value = False
    before = row()
    after = row(1, "Ops", 7)
    query = reads(api, monkeypatch, before, before, after, after)
    preview = api.manage(True, "ops", test=True)
    assert preview["status"] == "planned" and preview["activation"] == "restart_after_apply"
    assert preview["result"] is True and not preview["changes"] and preview["restart_required"]
    cursor.execute.assert_not_called()
    applied = api.manage(True, "ops", confirm=True)
    assert applied["result"] and applied["changes"] == preview["plan"]
    assert applied["activation"] == "restart_required" and applied["status"] == "applied"
    assert applied["restart_required"] and "Agent" in applied["comment"]
    assert api.manage(True, "ops", confirm=True)["changes"] == {}
    cursor.execute.assert_called_once()
    sql, params = cursor.execute.call_args.args
    assert "sp_set_sqlagent_properties" in sql and "@use_databasemail" in sql
    assert "@databasemail_profile" in sql and "@email" not in sql
    assert "Ops" in params and "Ops" not in sql and "@rc" in sql
    assert query.call_args_list[0].args[2] == ("ops",)


def test_save_only_drift(agent, monkeypatch):
    api, conn = agent
    cursor = conn.cursor.return_value
    cursor.nextset.return_value = False
    item = row(1, "Ops", 7)
    reads(api, monkeypatch, item, item)
    result = api.manage(True, "Ops", save_in_sent_folder=True, confirm=True)
    assert result["phase"] == "verify" and result["status"] == "uncertain"
    assert result["activation"] == "inspect"
    assert not result["result"] and result["restart_required"]
    sql, _ = cursor.execute.call_args.args
    assert "@email_save_in_sent_folder" in sql and "databasemail" not in sql


def test_disable_clears_association_only(agent, monkeypatch):
    api, conn = agent
    cursor = conn.cursor.return_value
    cursor.nextset.return_value = False
    reads(api, monkeypatch, row(1, "Old", 9, None, None), row(requested=None, canonical=None))
    assert api.disable(confirm=True)["result"]
    sql, params = cursor.execute.call_args.args
    assert "@email" not in sql and "delete" not in sql.lower() and "" in params


@pytest.mark.parametrize("args", [dict(enabled=1, test=True), dict(enabled=True, test=True),
                                  dict(enabled=False, confirm=1), dict(enabled=False, test="false"),
                                  dict(enabled=True, profile_name=" ", test=True),
                                  dict(enabled=False, test=True, save_in_sent_folder=1)])
def test_invalid_before_connection(agent, args):
    api, _ = agent
    assert api.manage(**args)["result"] is False
    api.connect.assert_not_called()


@pytest.mark.parametrize("bad", [row(requested=None, canonical=None), row(enabled=2), row(active=-1)])
def test_bad_metadata_or_missing_profile_blocks_write(agent, monkeypatch, bad):
    api, conn = agent
    reads(api, monkeypatch, bad)
    assert api.manage(True, "Ops", confirm=True)["result"] is False
    conn.cursor.assert_not_called()


def test_recreated_profile_is_not_verified(agent, monkeypatch):
    api, conn = agent
    conn.cursor.return_value.nextset.return_value = False
    reads(api, monkeypatch, row(), row(1, "Ops", 8, 8))
    assert api.manage(True, "Ops", confirm=True)["result"] is False
    conn.cursor.return_value.execute.assert_called_once()


def test_write_failure_is_sanitized_and_not_retried(agent, monkeypatch):
    api, conn = agent
    reads(api, monkeypatch, row())
    cursor = conn.cursor.return_value
    cursor.nextset.side_effect = RuntimeError("private")
    result = api.manage(True, "Ops", confirm=True)
    assert result["result"] is False and "private" not in str(result)
    cursor.execute.assert_called_once()


def test_save_only_verified_and_repeat(agent, monkeypatch):
    api, conn = agent
    cursor = conn.cursor.return_value
    cursor.nextset.return_value = False
    item = row(1, "Ops", 7)
    results = []
    for flag in (1, 0, 0):
        for entry in (item, {"email_save_in_sent_folder": flag}):
            results.append({"columns": list(entry), "rows": [entry]})
    monkeypatch.setattr(api._mail, "execute_query", MagicMock(side_effect=results))
    applied = api.manage(True, "Ops", save_in_sent_folder=False, confirm=True)
    assert applied["result"] and applied["changes"] == {
        "save_in_sent_folder": {"old": True, "new": False}
    }
    repeat = api.manage(True, "Ops", save_in_sent_folder=False, test=True)
    assert repeat["status"] == "noop" and repeat["activation"] == "unknown"
    assert repeat["result"] and not repeat["restart_required"] and not repeat["changes"]
    cursor.execute.assert_called_once()


def test_no_write_without_prerequisites(agent, monkeypatch):
    api, conn = agent
    monkeypatch.setattr(api._mail, "capabilities", lambda _: {"enabled": False, "broker": True})
    result = api.manage(True, "Ops", confirm=True)
    assert result["result"] is False and result["status"] == "failed"
    conn.cursor.assert_not_called()


@pytest.mark.parametrize("value", [None, "0", 2])
def test_unreadable_save_does_not_mean_false(agent, monkeypatch, value):
    api, conn = agent
    reads(api, monkeypatch, row(), save=value)
    assert api.manage(True, "Ops", confirm=True)["result"] is False
    conn.cursor.assert_not_called()


def test_readback_reports_confirmed_subset_only(agent, monkeypatch):
    api, conn = agent
    conn.cursor.return_value.nextset.return_value = False
    reads(api, monkeypatch, row(), row(1, "Ops", 7))
    result = api.manage(True, "Ops", save_in_sent_folder=True, confirm=True)
    assert result["result"] is False and result["status"] == "partial"
    assert result["activation"] == "inspect"
    assert result["changes"] == {"enabled": {"old": False, "new": True},
                                 "profile_name": {"old": None, "new": "Ops"}}
    conn.cursor.return_value.execute.assert_called_once()


def test_configured_settings_roundtrip(agent, monkeypatch):
    api, conn = agent
    reads(api, monkeypatch, row(1, "Ops", 7, None, None), row(1, "Ops", 7))
    settings = api.info()["item"]["settings"]
    assert settings == dict(enabled=True, profile_name="Ops", save_in_sent_folder=False)
    result = api.manage(**settings, test=True)
    assert result["status"] == "noop" and result["changes"] == {}
    conn.cursor.assert_not_called()