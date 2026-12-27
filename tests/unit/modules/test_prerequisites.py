"""Read-only preflight never treats missing information as authorization."""

import json
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_mod as api


@pytest.mark.parametrize("name,kind", [
    ("LocalSystem", "local_system"), (r"NT AUTHORITY\SYSTEM", "local_system"),
    (r"NT SERVICE\salt-minion", "virtual_service"), (r"CORP\svc$", "managed_or_machine"),
    (r"CORP\alice", "domain_user"), (r"HOST\bob", "local_user"), (None, "unknown"),
])
def test_identity(name, kind):
    assert api._preflight.identity(name, "HOST")["kind"] == kind


def test_sanitized_failure(monkeypatch, caplog):
    sentinel = "PRIVATE_DIAGNOSTIC"
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    monkeypatch.setattr(api, "connect", Mock(side_effect=RuntimeError(sentinel)))
    result = api.prerequisites()
    assert not result["result"] and result["sql"] is None
    assert sentinel not in json.dumps(result) + caplog.text
    assert all(check["status"] != "met" for check in result["requirements"].values())


def test_limited(monkeypatch):
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    conn = Mock()
    monkeypatch.setattr(api, "connect", Mock(return_value=conn))
    query = Mock(return_value={"rows": [{"login_name": "reader", "sysadmin": 0,
                                        "authentication": "SQL", "alter_settings": 0,
                                        "view_any_database": 1, "backup_database": 0}]})
    monkeypatch.setattr(api, "execute_query", query)
    result = api.prerequisites(database_name="Lab")
    assert result["result"] and result["sql"]["login_name"] == "reader"
    assert result["requirements"]["configuration"]["status"] == "missing"
    assert result["requirements"]["inventory"]["status"] == "met"
    assert result["requirements"]["backup"]["status"] == "missing"
    assert result["requirements"]["audit"]["status"] == "unknown"
    assert result["requirements"]["backup"]["service_files"]
    conn.close.assert_called_once()
    assert query.call_args.args[1].strip().startswith("SELECT")


def test_no_database_no_backup_claim(monkeypatch):
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    monkeypatch.setattr(api, "connect", Mock())
    monkeypatch.setattr(api, "execute_query", Mock(return_value={"rows": [{"backup_database": 1}]}))
    assert api.prerequisites()["requirements"]["backup"]["status"] == "unknown"

