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
