import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from saltext.mssql.returners import win_mssql_mod as audit


@pytest.fixture
def output(monkeypatch, tmp_path):
    path = tmp_path / "private" / "jobs.jsonl"
    monkeypatch.setattr(audit, "__opts__", {"win_mssql.returner.path": str(path)}, raising=False)
    return path


def test_nested_failed_state(output):
    audit.returner({"id": "001", "jid": "0123", "fun": "state.apply", "success": True,
                    "fun_args": ["SECRET"], "return": {"host": {"SECRET": {
                        "result": False, "comment": "SECRET", "changes": {"sql": "SECRET"}}}}})
    line = output.read_text()
    assert "SECRET" not in line
    row = json.loads(line)
    assert row["schema_version"] == 1
    assert row["success"] is False
    assert row["failed_states"] == 1
    assert row["id"] == "001" and row["jid"] == "0123"


def test_concurrent_inventory(output):
    def write(i):
        audit.returner({"id": "db-1", "jid": str(i), "fun": "win_mssql.inventory",
                        "return": {"result": True, "instances": [{"name": "DEV",
                        "probe_status": "available", "server_info": "SECRET"}]}})
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(50)))
    lines = output.read_text().splitlines()
    assert len(lines) == 50
    assert {json.loads(line)["jid"] for line in lines} == {str(i) for i in range(50)}
    assert all("SECRET" not in line and "DEV" in line for line in lines)


def test_unknown_fields(output):
    audit.returner({"fun": "SECRET", "id": {"SECRET": True}, "jid": "SECRET",
                    "success": "SECRET", "return": "SECRET"})
    assert not output.exists() or "SECRET" not in output.read_text()


def test_io_failure(output, caplog):
    output.parent.touch()
    with pytest.raises(OSError):
        audit.returner({"fun": "win_mssql.inventory", "return": "SECRET"})
    assert "SECRET" not in caplog.text


def test_ping_projection(output):
    audit.returner({"fun": "win_mssql.ping", "return": {"result": True, "connected": False,
                    "instance_name": "DEV", "sql": "SECRET"}})
    row = json.loads(output.read_text())
    assert row["instance_name"] == "DEV"
    assert row["success"] is False
    assert "SECRET" not in str(row)


@pytest.mark.parametrize("container", ["data", "return", "children", "minion-01"])
def test_wrapper_cannot_mask_failure(output, container):
    wrapped = {"result": True, container: [{"task": {"result": False,
               "changes": {"result": False, "password": "SECRET"}}}]}
    audit.returner({"fun": "state.orchestrate", "return": wrapped})
    row = json.loads(output.read_text())
    assert row["success"] is False and row["failed_states"] == 1
    assert "SECRET" not in output.read_text()


def test_leaf_changes_are_not_state_returns(output):
    leaf = {"name": "task", "result": True, "changes": {"result": False}, "comment": "ok"}
    audit.returner({"fun": "state.apply", "return": {"task": leaf}})
    row = json.loads(output.read_text())
    assert row["success"] is True and row["failed_states"] == 0


@pytest.mark.parametrize("fun", ["win_mssql.ping", "win_mssql.server_info"])
@pytest.mark.parametrize("payload", [None, "SECRET", {}])
def test_missing_instance_name(output, fun, payload):
    audit.returner({"fun": fun, "return": payload})
    row = json.loads(output.read_text())
    assert row["instance_name"] is None and row["success"] is False


def test_complete_state_leaf_excludes_extra_metadata(output):
    leaf = {"name": "job", "result": True, "changes": {}, "comment": "ok",
            "diagnostics": {"result": False}}
    audit.returner({"fun": "state.single", "return": {"task": leaf}})
    assert json.loads(output.read_text())["success"] is True
