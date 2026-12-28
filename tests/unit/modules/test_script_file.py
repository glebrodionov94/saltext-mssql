"""Offline contract for trusted SQL files; never open a real ODBC connection."""

import hashlib
import os
from unittest.mock import Mock, call

import pytest

from saltext.mssql.modules import win_mssql_script_mod as api
from saltext.mssql.utils import _connection


@pytest.fixture
def provider(monkeypatch):
    connect = Mock()
    connect.return_value.cursor.return_value.nextset.return_value = False
    monkeypatch.setattr(_connection, "connect", connect)
    monkeypatch.setattr(api, "__pillar__", {}, raising=False)
    monkeypatch.setattr(api, "__salt__", {}, raising=False)
    return connect


@pytest.mark.skipif(os.name != "nt", reason="Windows fixed-drive checks")
@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "utf-16-be"])
def test_preview(tmp_path, provider, encoding):
    data = "select N'\u2603'\nGO 2 -- repeat\nselect 3".encode(encoding)
    if encoding == "utf-16-be":
        data = b"\xfe\xff" + data
    path = tmp_path / "trusted.SQL"
    path.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    cache = Mock(return_value=str(path))
    api.__salt__["cp.cache_file"] = cache
    for source in (str(path), "salt://db/trusted.SQL"):
        result = api.execute_file(source, test=True, saltenv="qa", source_hash=digest.upper())
        assert result["result"] is True and result["sha256"] == digest
        assert result["status"] == "planned" and result["batches_completed"] == 0
        assert result["batches"] == 3 and result["comment"]
        assert not result["changes"] and result["plan"]["file"]["action"] == "execute"
    cache.assert_called_once_with("salt://db/trusted.SQL", saltenv="qa")
    provider.assert_not_called()


@pytest.fixture
def script(monkeypatch, provider):
    from saltext.mssql.utils import _script_file

    read = Mock(return_value=b"SELECT 1")
    monkeypatch.setattr(_script_file, "_read", read)
    return read


@pytest.mark.parametrize("options", [
    {}, {"confirm": 1}, {"confirm": "True"}, {"test": 0}, {"timeout": True},
    {"timeout": 0}, {"timeout": 86401}, {"database": ""}, {"instance_name": "x;y"},
    {"encoding": "unicode_escape"}, {"saltenv": "../x"}, {"source_hash": "0" * 64},
    {"source_hash": "x"},
])
def test_invalid_options(script, provider, options):
    if options and "confirm" not in options:
        options["confirm"] = True
    assert api.execute_file("C:/x.sql", **options)["result"] is False
    provider.assert_not_called()


@pytest.mark.parametrize("path", [
    "x.sql", "C:x.sql", "//host/share/x.sql", "C:/x:ads.sql", "C:/nul.sql", "C:/x.txt",
    "salt://../x.sql", "salt://x.sql?saltenv=prod", "salt://x:y.sql", "https://host/x.sql",
])
def test_invalid_path(path, provider):
    cache = Mock()
    api.__salt__["cp.cache_file"] = cache
    assert api.execute_file(path, confirm=True)["result"] is False
    cache.assert_not_called()
    provider.assert_not_called()


@pytest.mark.parametrize("text", [
    "GO 0", "go 101", "GO -2", "GO;", "GO 1.5", " :r other.sql", ":setvar X abc",
    "!! whoami", "QUIT", "EXIT(SELECT 1)", "/*", "'", "[", '"', "\0",
])
def test_preflight_entire_file(script, provider, text):
    script.return_value = ("SELECT 'secret'\nGO\nSELECT 2\n" + text).encode()
    result = api.execute_file("C:/x.sql", confirm=True)
    assert result["result"] is False and "secret" not in str(result)
    provider.assert_not_called()


def test_one_session(script, provider, monkeypatch):
    from saltext.mssql.utils import _script_file

    # Equal clock ticks: (224.2 + 300) - 224.2 rounds just above 300.
    monkeypatch.setattr(_script_file, "monotonic", lambda: 224.2)
    first = "SELECT 'a''\nGO\n:r\nb', [a]]\nGO\nb], \"a\nGO\nb\"\n/* /* */\nGO\n*/\n"
    last = "PRINT '$(ESCAPE_SQUOTE(JOBID))'"
    script.return_value = (first + "gO 2 -- twice\r\n" + last).encode()
    cursor = provider.return_value.cursor.return_value
    cursor.nextset.side_effect = [True, False, None, False]
    result = api.execute_file("C:/x.sql", instance_name="LAB", database="msdb", confirm=True)
    assert result["result"] is True and result["batches"] == 3
    script.assert_called_once()
    provider.assert_called_once_with("LAB", {}, 300, "msdb")
    assert cursor.execute.call_args_list == [call(first), call(first), call(last)]
    assert cursor.nextset.call_count == 4
    assert 0 < provider.return_value.timeout <= 300
    provider.return_value.close.assert_called_once()


def test_late_error(script, provider):
    script.return_value = b"SELECT 'secret'\nGO 3"
    cursor = provider.return_value.cursor.return_value
    cursor.nextset.side_effect = [False, RuntimeError("secret")]
    result = api.execute_file("C:/x.sql", confirm=True)
    assert result["result"] is False and "secret" not in str(result)
    assert result["status"] == "uncertain" and result["batches_completed"] == 1
    assert result["phase"] == "execute" and result["batches"] == 3
    assert "batch 2" in result["comment"] and "partial" in result["comment"]
    assert cursor.execute.call_count == 2
    provider.return_value.close.assert_called_once()


@pytest.mark.parametrize("data", [b"-- comment", b"\xff", b"X" * 101, b"SELECT 1\nGO\n:connect x"],
                         ids=["empty", "decode", "size", "directive"])
def test_bad_file(monkeypatch, script, provider, data):
    from saltext.mssql.utils import _script_file

    monkeypatch.setattr(_script_file, "_LIMIT", 100)
    script.return_value = data
    assert api.execute_file("C:/x.sql", test=True)["result"] is False
    provider.assert_not_called()


def test_budget_exhausted(monkeypatch, script, provider):
    from saltext.mssql.utils import _script_file

    script.return_value = b"SELECT 1\nGO 2"
    monkeypatch.setattr(_script_file, "monotonic", Mock(side_effect=[0, 0.1, 1, 3]))
    result = api.execute_file("C:/x.sql", timeout=2, confirm=True)
    assert result["result"] is False and "batch 2" in result["comment"]
    provider.return_value.cursor.return_value.execute.assert_called_once()
    provider.return_value.close.assert_called_once()


def test_max_batches(script, provider):
    script.return_value = b"SELECT 1\nGO 100\n" * 100
    assert api.execute_file("C:/x.sql", test=True)["batches"] == 10000
    script.return_value += b"SELECT 2"
    assert api.execute_file("C:/x.sql", confirm=True)["result"] is False
    provider.assert_not_called()


@pytest.mark.parametrize("directive", ["RESET", "LIST", "ED"])
def test_bare_sqlcmd(script, provider, directive):
    script.return_value = ("SELECT 1\nGO\n" + directive).encode()
    assert api.execute_file("C:/x.sql", confirm=True)["result"] is False
    provider.assert_not_called()
