"""One-shot local database copying."""

from saltext.mssql.modules import win_mssql_database_mod as db


def test_refuse_before_connect(monkeypatch):
    monkeypatch.setattr(db, "__pillar__", {}, raising=False)
    for options in ({}, {"confirm": 1}, {"test": "False"}, {"test": True, "overwrite": True}):
        reply = db.copy("Sales", "SalesCopy", **options)
        assert reply["result"] is False and reply["phase"] == "input"
    for target in ("Sales", "sales", "master", "../test", ""):
        assert db.copy("Sales", target, test=True)["phase"] == "input"


def test_changed_media_is_not_deleted(tmp_path):
    from saltext.mssql.utils import _database_copy as copying
    from saltext.mssql.utils._restore import Refusal
    import pytest

    path = tmp_path / "file.bak"
    path.write_bytes(b"abc")
    original = path.stat()
    path.rename(tmp_path / "previous.bak")
    path.write_bytes(b"new")
    with pytest.raises(Refusal):
        copying._cleanup(path, original)
    assert path.read_bytes() == b"new"
    copying._cleanup(path, path.stat())
    assert not path.exists()


def test_copy_recheck_failure_is_not_preview(monkeypatch):
    from unittest.mock import Mock
    from saltext.mssql.utils import _database_copy as copying

    monkeypatch.setattr(db, "__pillar__", {}, raising=False)
    monkeypatch.setattr(copying._connection, "connect", Mock())
    defaults = dict(is_clustered=0, backup_dir="D:/Backup", data_dir="D:/Data", log_dir="D:/Log")
    monkeypatch.setattr(copying, "_query", Mock(return_value=[defaults]))
    monkeypatch.setattr(copying, "_files", Mock(return_value={}))
    monkeypatch.setattr(copying._media, "inputs", Mock())
    monkeypatch.setattr(copying._media, "preflight", Mock(side_effect=[1, 1, 2]))
    monkeypatch.setattr(copying._media, "apply", Mock())
    monkeypatch.setattr(copying._restore, "inputs", Mock(return_value=([], {})))
    monkeypatch.setattr(copying._restore, "_vacant", Mock())
    preview = db.copy("Sales", "SalesCopy", test=True)
    assert preview["plan"] == {"database": {"old": None, "new": "SalesCopy"}}
    assert preview["status"] == "planned" and not preview["changes"]
    result = db.copy("Sales", "SalesCopy", confirm=True)
    assert result["result"] is False and result["phase"] == "recheck"
    assert result["mode"] == "apply" and not result["uncertain"]
    copying._media.apply.assert_not_called()
