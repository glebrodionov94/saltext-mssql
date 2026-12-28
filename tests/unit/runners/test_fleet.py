from datetime import datetime
from unittest.mock import MagicMock

import pytest
import salt.client

from saltext.mssql.runners import win_mssql_mod as fleet


@pytest.fixture
def client(monkeypatch):
    local = MagicMock()
    monkeypatch.setattr(fleet, "__opts__", {}, raising=False)
    monkeypatch.setattr(salt.client, "get_local_client", lambda mopts: local)
    return local.__enter__.return_value


def test_partial(client):
    targets = ["001", "bad", "slow", "unknown"]
    item = {"name": "DEV", "instance_id": "MSSQL16.DEV", "probe_status": "available", "product_version": "16.0", "error": "SECRET"}
    client.cmd_iter.return_value = iter([
        {"jid": "123", "minions": targets[:3]},
        {"001": {"ret": {"result": True, "instances": [item]}}},
        {"bad": {"retcode": 1, "ret": "SECRET"}},
    ])
    report = fleet.inventory(targets, expr_form="list", timeout=7)
    client.cmd_iter.assert_called_once_with(targets, "win_mssql.inventory", tgt_type="list", timeout=7, yield_pub_data=True)
    assert [report[x]["outcome"] for x in targets] == ["success", "failed", "timed_out", "missing"]
    assert report["001"]["instances"][0]["name"] == "DEV"
    assert report["001"]["instances"][0]["instance_id"] == "MSSQL16.DEV"
    assert datetime.fromisoformat(report["001"]["timestamp"]).utcoffset().total_seconds() == 0
    assert "SECRET" not in str(report)


@pytest.mark.parametrize("view", ["status", "compliance"])
def test_views(client, view):
    item = {"name": "DEV", "instance_id": "MSSQL16.DEV", "probe_status": "available", "product_version": "16.0"}
    client.cmd_iter.return_value = iter([
        {"minions": ["a", "b", "c"]},
        {"a": {"ret": {"result": True, "instances": [item]}}},
        {"b": {"ret": {"result": True, "instances": [dict(item, probe_status="unavailable")]}}},
        {"c": {"failed": True}},
    ])
    if view == "status":
        report = fleet.status("sql-*")
        assert report["a"]["healthy"] is True
        assert report["b"]["healthy"] is False
        assert report["c"]["healthy"] is None
    else:
        report = fleet.compliance("sql-*", required_version="16.0")
        assert report["a"]["compliant"] is True
        assert report["b"]["compliant"] is False
        assert report["c"]["compliant"] is None
    assert report["c"]["outcome"] == "missing"


def test_invalid_timeout(client):
    with pytest.raises(salt.exceptions.SaltInvocationError):
        fleet.inventory(timeout=True)
    client.cmd_iter.assert_not_called()


def test_loader(tmp_path):
    import salt.config
    import salt.loader
    from saltext.mssql import PACKAGE_ROOT

    opts = salt.config.DEFAULT_MINION_OPTS.copy()
    for key in ("cachedir", "pki_dir", "sock_dir", "conf_dir", "extension_modules", "log_file", "pidfile"):
        opts[key] = str(tmp_path / key)
    opts.update(root_dir=str(tmp_path), file_client="local", id="fixture27", minion_id_caching=False,
                file_roots={"base": []}, pillar_roots={"base": []}, runner_dirs=[str(PACKAGE_ROOT / "runners")],
                returner_dirs=[str(PACKAGE_ROOT / "returners")])
    runners = salt.loader.runner(opts, whitelist=["win_mssql_mod", "win_mssql"])
    for name in ("inventory", "status", "compliance"):
        assert callable(runners["win_mssql." + name])
    returns = salt.loader.returners(opts, {}, whitelist=["win_mssql_mod", "win_mssql"])
    assert callable(returns["win_mssql.returner"])


@pytest.mark.parametrize("version", [False, 16, "", "16", "16.x", "16.0 ", "16.0.0.0.0"])
def test_invalid_version_before_publish(client, version):
    with pytest.raises(salt.exceptions.SaltInvocationError):
        fleet.compliance(required_version=version)
    client.cmd_iter.assert_not_called()


def test_compliance_unknown_and_mixed_versions(client):
    def reply(*versions):
        return {"ret": {"result": True, "instances": [
            dict(name=str(i), probe_status="available", product_version=v)
            for i, v in enumerate(versions)]}}

    client.cmd_iter.return_value = iter([{"minions": ["a", "b", "c", "d"]}, {
        "a": reply("16.0", "SECRET"), "b": reply(None, "15.0"), "c": reply("16.0")}])
    report = fleet.compliance(required_version="16.0")
    assert report["a"]["compliant"] is None
    assert report["a"]["compliance_reason"] == "version_unknown"
    assert report["b"]["compliant"] is False
    assert report["b"]["compliance_reason"] == "version_mismatch"
    assert report["c"]["compliant"] is True and report["c"]["compliance_reason"] is None
    assert report["d"]["compliant"] is None and "SECRET" not in str(report)
