"""One-shot backup guards, without an engine or real backup devices."""

import os
from unittest.mock import Mock

import pytest

from saltext.mssql.modules import win_mssql_backup_mod as backup
from saltext.mssql.utils import _media as media
from tests.unit.modules.test_win_mssql_media import server as server


@pytest.fixture
def providers(monkeypatch):
    probe = Mock(return_value={"result": True, "s3_backup_supported": True})
    run = Mock(return_value={"result": True})
    monkeypatch.setattr(backup, "capabilities", probe)
    monkeypatch.setattr(backup, "_run", run)
    return probe, run


@pytest.mark.parametrize(
    "options",
    [
        {"compression": "False"},
        {"copy_only": "False"},
        {"compression": 1},
        {"copy_only": None},
        {"stats": True},
        {"stats": -1},
        {"stats": 101},
        {"stats": 1.5},
        {"timeout": False},
        {"timeout": -1},
        {"timeout": 0.1},
        {"timeout": "0"},
        {"backup_type": "unknown"},
        {"backup_type": "log", "copy_only": True},
    ],
)
def test_refuse_options_before_s3_probe(providers, options):
    probe, run = providers
    result = backup.backup_database("Lab", "s3://store.invalid/lab/nightly.bak", **options)
    run.assert_not_called()
    probe.assert_not_called()
    assert result["result"] is False


@pytest.mark.parametrize(
    "path",
    [
        r"C:\Lab\NUL.bak",
        r"C:\Lab\COM1",
        r"C:\Lab\data.bak:stream",
        r"C:\Lab\..\data.bak",
        r"C:\Lab\data.bak.",
        r"\\.\PhysicalDrive0",
        r"\\?\GLOBALROOT\Device\HarddiskVolume1\data.bak",
        r"\\host\share",
        r"\\host\share\NUL",
        r"\\user:Sentinel@host\share\data.bak",
    ],
)
def test_unsafe_disk_target_never_written(providers, path, caplog):
    probe, run = providers
    result = backup.backup_database("Lab", path)
    run.assert_not_called()
    probe.assert_not_called()
    assert result["result"] is False
    assert "Sentinel" not in repr(result) + caplog.text


@pytest.mark.parametrize("path", ["C:/Lab/db.bak", r"\\host\share\db.bak", r"\\?\C:\Lab\db.bak"])
def test_explicit_options_preserve_path_and_boundaries(providers, path):
    probe, run = providers
    result = backup.backup_database(
        "Lab]1", path, compression=True, copy_only=True, stats=0, timeout=86400
    )
    assert result["result"] is True
    probe.assert_not_called()
    run.assert_called_once_with(
        f"BACKUP DATABASE [Lab]]1] TO DISK = N'{path}' WITH COPY_ONLY, COMPRESSION, CHECKSUM",
        "MSSQLSERVER",
        86400,
    )


@pytest.mark.parametrize("interference", ["append", "link"])
def test_reservation_must_still_be_empty_and_exclusive(server, monkeypatch, interference):
    path = server.path
    original = type(path).lstat
    changed = False

    def interfere(target, *args, **kwargs):
        nonlocal changed
        if target == path and target.exists() and not changed:
            changed = True
            if interference == "append":
                target.write_bytes(b"not ours")
            else:
                os.link(target, target.with_suffix(".link"))
        return original(target, *args, **kwargs)

    monkeypatch.setattr(type(path), "lstat", interfere)
    result = server.apply()
    assert changed and result["changed"] and path.exists()
    assert not server.writes
    assert not result["result"] and not result["verified"] and result["phase"] == "reserve"


def test_extra_link_during_backup_invalidates_verification(server, monkeypatch):
    query = media._query

    def linked(conn, sql, args=()):
        rows = query(conn, sql, args)
        if sql.startswith("BACKUP"):
            os.link(server.path, server.path.with_suffix(".link"))
        return rows

    monkeypatch.setattr(media, "_query", linked)
    result = server.apply()
    assert result["changed"] and len(server.writes) == 1 and server.path.exists()
    assert not result["result"] and not result["verified"] and result["phase"] == "header"


@pytest.mark.parametrize(
    "fields",
    [{"used": False}, {"file_exists": 0.0}, {"file_is_a_directory": 0.0}, {"parent_directory_exists": 1.0}],
)
def test_malformed_vacancy_after_preview_never_reserves(server, fields):
    token = server.call()["preview_id"]
    server.probe.update(fields)
    result = server.call(test=False, confirm=True, preview_id=token)
    assert not server.writes and not server.path.exists()
    assert not result["result"] and not result["changed"] and result["phase"] == "preflight"


def test_sql_bit_vacancy_and_integer_count(server):
    server.probe.update(file_exists=False, file_is_a_directory=False, parent_directory_exists=True)
    assert server.apply()["verified"] is True


@pytest.mark.parametrize("name", [{"secret": "Sentinel"}, "Lab ", "Lab\x00Sentinel", "😀" * 65])
def test_invalid_database_not_echoed_or_probed(providers, name, caplog):
    probe, run = providers
    result = backup.backup_database(name, "s3://store.invalid/lab/nightly.bak")
    assert result["result"] is False and "Sentinel" not in repr(result) + caplog.text
    run.assert_not_called()
    probe.assert_not_called()
