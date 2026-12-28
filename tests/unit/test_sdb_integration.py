"""Local Salt compiler and loader checks with process-only credentials and fake ODBC."""

import json
import logging
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import salt.beacons
import salt.loader
import salt.pillar
import salt.utils.sdb
from salt.utils.event import SaltEvent

from saltext.mssql import PACKAGE_ROOT
from saltext.mssql.utils import _platform

KEY = "SALTEXT_MSSQL_FIXTURE_PASSWORD"
URI = f"sdb://fixture/{KEY}"
MARKER = "SyntheticOnlySdb8"
PROFILE = """win_mssql:
  instances:
    MSSQLSERVER:
      authentication: sql
      username: fixture
      password: {{ salt['sdb.get']('URI', strict=True) | tojson }}
""".replace("URI", URI)


@pytest.fixture
def local(minion_opts, monkeypatch):
    root = Path(minion_opts["root_dir"])
    files = root / "files"
    pillar = root / "pillar"
    files.mkdir()
    pillar.mkdir()
    (pillar / "top.sls").write_text("base:\n  '*':\n    - profile\n", encoding="utf-8")
    (pillar / "profile.sls").write_text(PROFILE, encoding="utf-8")
    minion_opts.update(
        {
            "id": root.parent.name,
            "file_client": "local",
            "minion_id_caching": False,
            "fileserver_backend": ["roots"],
            "file_roots": {"base": [str(files)]},
            "pillar_roots": {"base": [str(pillar)]},
            "ext_pillar": [],
            "extension_modules": str(root / "extmods"),
            "log_file": str(root / "minion.log"),
            "pidfile": str(root / "minion.pid"),
            "winrepo_remotes": [],
            "winrepo_remotes_ng": [],
            "module_dirs": [str(PACKAGE_ROOT / "modules")],
            "returner_dirs": [str(PACKAGE_ROOT / "returners")],
            "beacons_dirs": [str(PACKAGE_ROOT / "beacons")],
            "win_mssql.returner.path": str(root / "returns.jsonl"),
            "fixture": {"driver": "env"},
        }
    )
    monkeypatch.setattr(_platform, "is_windows", lambda: True)
    driver = MagicMock()
    monkeypatch.setitem(sys.modules, "pyodbc", driver)
    driver.drivers.return_value = ["ODBC Driver 18 for SQL Server"]
    cursor = driver.connect.return_value.cursor.return_value
    cursor.description = [("connected",)]
    cursor.__iter__.return_value = [(1,)]
    return minion_opts, driver


def assert_clean(*values):
    text = repr(values).casefold()
    for forbidden in (MARKER.lower(), "driver=", "pwd=", "uid=", "sdb://"):
        assert forbidden not in text


@contextmanager
def compile_profile(local, caplog):
    # Salt itself prints rendered Pillar at DEBUG; keep the compiler at INFO.
    caplog.set_level(logging.INFO, logger="salt.template")
    opts, _ = local
    with patch.object(salt.utils.sdb, "sdb_get", wraps=salt.utils.sdb.sdb_get) as lookup:
        compiler = salt.pillar.Pillar(opts, {}, opts["id"], "base")
        try:
            pillar = compiler.compile_pillar()
        finally:
            compiler.destroy()
        opts["pillar"] = pillar
        yield pillar, salt.loader.minion_mods(opts)
        assert lookup.call_count == 1
        assert lookup.call_args.args[0] == URI
        args, kwargs = lookup.call_args
        assert (args[3] if len(args) > 3 else kwargs["strict"]) is True


def test_local_sdb_ping_beacon_and_returner(local, monkeypatch, caplog):
    opts, driver = local
    monkeypatch.setenv(KEY, MARKER)
    with compile_profile(local, caplog) as (pillar, modules):
        assert not pillar.get("_errors")
        assert pillar["win_mssql"]["instances"]["MSSQLSERVER"]["password"] == MARKER
        success = modules["win_mssql.ping"]()
        assert success["result"] is True and success["connected"] is True
        assert f"UID={{fixture}};PWD={{{MARKER}}};" in driver.connect.call_args.args[0]
        from concurrent.futures import Future
        from saltext.mssql.utils import _monitoring

        probes = []

        def submit(fn, *args):
            future = Future()
            try:
                future.set_result(fn(*args))
            except Exception as exc:
                future.set_exception(exc)
            probes.append(type(future.exception()).__name__ if future.exception() else future.result().get("connected"))
            return future

        monkeypatch.setattr(_monitoring._POOL, "submit", submit)
        beacon = salt.beacons.Beacon(opts, modules)
        config = {"win_mssql_connection": []}
        assert beacon.process(config, {}) == []
        assert probes == [True]
        driver.connect.side_effect = RuntimeError(driver.connect.call_args.args[0])
        failure = modules["win_mssql.ping"]()
        assert failure["result"] is False and failure["error_type"] == "ODBCError"
        assert beacon.process(config, {}) == []  # consume success, submit failing probe
        (event,) = beacon.process(config, {})
        packet = SaltEvent.pack(event["tag"], event["data"])
        tag, data = SaltEvent.unpack(packet)
        assert tag.endswith("/win_mssql_connection/MSSQLSERVER/down")
        assert data["error"] == "SQL Server connectivity probe failed"
        assert failure["error"] == "ODBC connection failed"
        returns = salt.loader.returners(opts, modules)
        for result in (success, failure):
            job = {"id": opts["id"], "fun": "win_mssql.ping", "return": result, "extra": MARKER}
            returns["win_mssql.returner"](job)
        lines = Path(opts["win_mssql.returner.path"]).read_text(encoding="utf-8").splitlines()
        assert [json.loads(line)["success"] for line in lines] == [True, False]
        assert failure["error"] in caplog.text
        assert_clean(success, failure, event, packet, lines, caplog.text)


@pytest.mark.parametrize("value", [None, "", "sdb://fixture/" + MARKER])
def test_invalid_env_value_stops_before_odbc(local, monkeypatch, caplog, value):
    _, driver = local
    if value is None:
        monkeypatch.delenv(KEY, raising=False)
    else:
        monkeypatch.setenv(KEY, value)
    with compile_profile(local, caplog) as (pillar, modules):
        assert not pillar.get("_errors")
        assert pillar["win_mssql"]["instances"]["MSSQLSERVER"]["password"] == value
        result = modules["win_mssql.ping"]()
        assert result["result"] is False and result["error_type"] == "InvalidProfile"
        assert "resolved credentials" in result["error"]
        driver.drivers.assert_not_called()
        driver.connect.assert_not_called()
        assert_clean(result, caplog.text)


def test_sdb_provider_error_fails_closed(local, monkeypatch, caplog):
    _, driver = local
    monkeypatch.setenv(KEY, MARKER)
    get = os.environ.get
    attempts = []

    def fail_lookup(key, default=None):
        if key == KEY:
            attempts.append(key)
            # Salt can log the original exception before the extension runs.
            raise RuntimeError("fixture SDB unavailable")
        return get(key, default)

    monkeypatch.setattr(os.environ, "get", fail_lookup)
    with compile_profile(local, caplog) as (pillar, modules):
        assert pillar["_errors"]
        assert attempts == [KEY]
        before = len(caplog.records)
        result = modules["win_mssql.ping"]()
        assert result["result"] is False and result["error_type"] == "InvalidProfile"
        assert result["error"] == "Pillar compilation failed"
        driver.drivers.assert_not_called()
        driver.connect.assert_not_called()
        # A Salt render error can include the template and its SDB URI.
        assert MARKER not in caplog.text
        assert "Pillar compilation failed" in caplog.text
        messages = [record.getMessage() for record in caplog.records[before:]]
        assert_clean(result, messages)
        assert "fixture SDB unavailable" not in repr((result, messages))
