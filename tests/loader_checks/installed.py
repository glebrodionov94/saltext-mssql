"""Explicitly run by tools/check_loaders.py outside the checkout, never via unit discovery."""

import inspect
import json
import platform
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
import salt.config
import salt.loader
import salt.version
from check_loaders import check_installed
from saltfactories.utils.functional import Loaders

WORK = Path.cwd()
SITE = WORK / "site"
CONTRACT = json.loads((WORK / "signatures.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module", autouse=True)
def installed():
    dist = check_installed(SITE)
    print(
        "Python", platform.python_version(), "Salt", salt.version.__version__, "wheel", dist.version
    )
    (entry,) = [ep for ep in dist.entry_points if ep.group == "salt.loader"]
    assert (entry.name, entry.value) == ("saltext.mssql", "saltext.mssql")
    with patch.dict(sys.modules, {"pyodbc": None}):
        package = entry.load()
        assert Path(package.__file__).resolve() == SITE / "saltext/mssql/__init__.py"
        assert package.PACKAGE_ROOT == SITE / "saltext/mssql"
        assert package.__version__ == dist.version
        with patch(
            "saltext.mssql.utils._discovery.cached_snapshot", return_value={"fixture": True}
        ):
            yield


@pytest.fixture(scope="module", name="loaders")
def salt_loaders():
    paths = {
        key: str(WORK / key)
        for key in ("cachedir", "pki_dir", "sock_dir", "log_file", "pidfile", "extension_modules")
    }
    config = {
        **paths,
        "id": WORK.name,
        "file_client": "local",
        "root_dir": str(WORK),
        "minion_id_caching": False,
        "file_roots": {"base": [str(WORK / "files")]},
        "pillar_roots": {"base": [str(WORK / "pillar")]},
        "fileserver_backend": ["roots"],
        "winrepo_remotes": [],
        "winrepo_remotes_ng": [],
        "winrepo_dir": str(WORK / "winrepo"),
        "winrepo_dir_ng": str(WORK / "winrepo_ng"),
        "win_mssql.returner.path": str(WORK / "returns.jsonl"),
    }
    for directory in ("conf", "files", "pillar", "pki_dir", "sock_dir", "extension_modules"):
        (WORK / directory).mkdir()
    conf = WORK / "conf/minion"
    conf.write_text(json.dumps(config), encoding="utf-8")
    opts = salt.config.minion_config(str(conf))
    for key in (*paths, "root_dir", "conf_file", "winrepo_dir", "winrepo_dir_ng"):
        assert Path(opts[key]).resolve().is_relative_to(WORK), (key, opts[key])
    for key in ("file_client", "file_roots", "pillar_roots", "id", "fileserver_backend"):
        assert opts[key] == config[key], key
    assert Path(opts["cachedir"]).resolve() == WORK / "cachedir"
    return Loaders(opts)


def check_functions(kind, loader):
    # Iterating LazyLoader itself imports unrelated Salt plugins. Resolve only our
    # virtual names, then inspect Salt's table of already loaded functions.
    for plugin in (SITE / "saltext/mssql" / kind).glob("win_mssql*.py"):
        getattr(loader, plugin.stem.removesuffix("_mod"))
    names = {name for name in loader._dict if name.startswith("win_mssql")}  # noqa: SLF001
    assert names == set(CONTRACT[kind]) and names, kind
    for name, signature in CONTRACT[kind].items():
        function = loader[name]
        assert callable(function), name
        origin = Path(inspect.getfile(inspect.unwrap(function))).resolve()
        assert origin.parent == SITE / "saltext/mssql" / kind, (name, origin)
        assert str(inspect.signature(function)) == signature, name
    print(kind, len(CONTRACT[kind]))


@pytest.mark.parametrize("kind", ["modules", "states", "grains", "beacons", "returners"])
def test_loader(loaders, kind):
    opts, modules = loaders.opts, loaders.modules
    # The factories state proxy calls state.single and hides the original signature.
    loader = {
        "modules": lambda: modules,
        "states": lambda: salt.loader.states(opts, modules, loaders.utils, loaders.serializers),
        "beacons": lambda: salt.loader.beacons(opts, modules),
        "grains": lambda: salt.loader.grain_funcs(opts),
        "returners": lambda: salt.loader.returners(opts, modules),
    }[kind]()
    check_functions(kind, loader)
    if kind == "grains":
        assert loaders.grains["win_mssql"] == {"fixture": True}


def test_runner(loaders):
    runner = salt.loader.runner(loaders.opts, whitelist=["win_mssql", "win_mssql_mod"])
    check_functions("runners", runner)
    item = {"name": "fixture", "probe_status": "available"}
    reply = {"result": True, "instances": [item]}
    with patch("salt.client.get_local_client", autospec=True) as local:
        client = local.return_value.__enter__.return_value
        client.cmd_iter.return_value = iter([{"minions": ["db", "slow"]}, {"db": {"ret": reply}}])
        report = runner["win_mssql.compliance"]("*", timeout=3)
    client.cmd_iter.assert_called_once_with(
        "*", "win_mssql.inventory", tgt_type="glob", timeout=3, yield_pub_data=True
    )
    assert report["db"]["instances"] == [item]
    assert report["db"]["compliant"] is True
    assert report["slow"]["outcome"] == "timed_out"
    assert report["slow"]["compliant"] is None


def test_missing_execution_refuses_each_state(loaders):
    states = salt.loader.states(loaders.opts, loaders.modules, loaders.utils, loaders.serializers)
    checked = set()
    for key in CONTRACT["states"]:
        name = key.split(".")[0]
        if name in checked:
            continue
        namespace = inspect.unwrap(states[key]).__globals__
        guard = namespace["__virtual__"]
        assert states.run(guard) == name
        with patch.dict(namespace, {"__salt__": {}}):
            allowed, reason = guard()
            assert allowed is False and reason, name
        checked.add(name)
    assert checked


def test_master_runner_stream_without_transport(loaders):
    # Salt's real cmd_iter processes publication and returns. Its event and
    # transport boundaries are inert: no live master, minion or database.
    from unittest.mock import MagicMock

    from salt.client import LocalClient

    config = WORK / "conf/master"
    config.write_text(
        json.dumps({"root_dir": str(WORK), "id": "isolated-master", "interface": "127.0.0.1"}),
        encoding="utf-8",
    )
    opts = salt.config.master_config(str(config))
    assert opts["__role"] == "master" and opts["id"] == "isolated-master"
    for key in ("cachedir", "pki_dir", "sock_dir", "log_file", "extension_modules"):
        assert Path(opts[key]).resolve().is_relative_to(WORK), key
    client = MagicMock()
    client.__enter__.return_value = client
    client.event.cpub = False
    client.cmd_iter = LocalClient.cmd_iter.__get__(client, LocalClient)
    client._get_timeout.return_value = 3
    client.run_job.return_value = {"jid": "123", "minions": ["001", "late", "bad"]}
    reply = {"result": True, "instances": [{"name": "DEV", "probe_status": "available"}]}
    client.get_iter_returns.return_value = iter(
        [{"001": {"ret": reply}}, {"bad": {"retcode": 1, "ret": "private-sentinel"}}]
    )
    with patch("salt.client.get_local_client", return_value=client) as factory:
        runner = salt.loader.runner(opts, whitelist=["win_mssql", "win_mssql_mod"])
        check_functions("runners", runner)
        targets = ["001", "late", "bad", "missing"]
        report = runner["win_mssql.status"](targets, expr_form="list", timeout=3)
    assert factory.call_args.kwargs["mopts"]["__role"] == "master"
    assert client.run_job.call_args.args[:2] == (targets, "win_mssql.inventory")
    assert [report[x]["outcome"] for x in targets] == ["success", "timed_out", "failed", "missing"]
    assert report["001"]["healthy"] is True and "private-sentinel" not in str(report)
    client.event.close_pub.assert_called_once_with()


def test_returner(loaders, monkeypatch):
    monkeypatch.setenv("ProgramData", str(WORK))
    path = WORK / "returns.jsonl"
    assert loaders.opts["win_mssql.returner.path"] == str(path)
    returners = salt.loader.returners(loaders.opts, loaders.modules)
    returners["win_mssql.returner"](
        {
            "id": "db",
            "fun": "win_mssql.ping",
            "return": {"result": True, "connected": True, "raw": "sentinel-private"},
        }
    )
    line = path.read_text(encoding="utf-8")
    assert "sentinel-private" not in line
    summary = json.loads(line)
    assert summary["schema_version"] == 1 and summary["success"] is True
    assert summary["fun"] == "win_mssql.ping" and summary["id"] == "db"


def test_windows_guards(loaders):
    # Inspect one installed __virtual__ per plugin, not a mock of the guard itself.
    for kind, loader in (
        ("modules", loaders.modules),
        ("grains", salt.loader.grain_funcs(loaders.opts)),
        ("beacons", salt.loader.beacons(loaders.opts, loaders.modules)),
    ):
        checked = set()
        for name in CONTRACT[kind]:
            module = name.split(".")[0]
            if module in checked:
                continue
            guard = inspect.unwrap(loader[name]).__globals__["__virtual__"]
            assert guard() == module
            with patch("platform.system", return_value="Linux"):
                enabled, reason = guard()
                assert enabled is False and "Windows" in reason, name
            checked.add(module)


class OfflineODBC:
    """Only the configuration read/write protocol; no driver or fallback connection."""

    rowcount = 1
    value = 2
    fail = False
    refused_reads = 0

    def __init__(self):
        self.writes = []

    def drivers(self):
        return ["ODBC Driver 18 for SQL Server"]

    def connect(self, connection, *, autocommit, timeout):
        assert autocommit is True and timeout > 0
        assert r"SERVER={localhost\LOADER_FIXTURE};" in connection
        return self

    def cursor(self):
        return self

    def close(self):
        pass

    def nextset(self):
        return False

    def execute(self, statement, params=()):
        if "FROM sys.configurations" in statement:
            assert not params and "FROM sys.configurations ORDER BY name" in statement
            if self.fail:
                self.refused_reads += 1
                raise RuntimeError("fixture refused read")
        elif statement == "EXEC sys.sp_configure ?, ?":
            assert params == ("fixture-option", 5)
            self.writes.append(params[1])
        else:
            assert statement == "RECONFIGURE"
            self.value = self.writes[-1]

    description = [
        (name,)
        for name in (
            "name",
            "value",
            "value_in_use",
            "minimum",
            "maximum",
            "is_dynamic",
            "is_advanced",
        )
    ]

    def __iter__(self):
        configured = self.writes[-1] if self.writes else self.value
        yield ("fixture-option", configured, self.value, 0, 100, True, False)


def test_configuration_lifecycle(loaders, monkeypatch):
    backend = OfflineODBC()
    monkeypatch.setitem(sys.modules, "pyodbc", backend)
    sls = WORK / "files/fixture.sls"
    sls.write_text(
        "fixture-option:\n"
        "  win_mssql_configuration.managed:\n"
        "    - instance_name: LOADER_FIXTURE\n"
        "    - value: {{ 2 + 3 }}\n",
        encoding="utf-8",
    )
    modules = loaders.modules
    high = modules["state.show_sls"]("fixture")
    assert {"value": 5} in high["fixture-option"]["win_mssql_configuration"]
    assert not backend.writes

    def apply(test, expected, changes, writes):
        raw = modules["state.apply"]("fixture", test=test).raw
        assert isinstance(raw, dict) and len(raw) == 1, raw
        (state,) = raw.values()
        assert state["name"] == "fixture-option" and state["result"] is expected, state
        assert state["changes"] == changes
        assert backend.writes == writes
        return state

    plan = {"value": {"old": 2, "new": 5}}
    apply(True, None, plan, [])
    assert backend.value == 2
    apply(False, True, plan, [5])
    assert backend.value == 5
    apply(False, True, {}, [5])
    backend.fail = True
    assert apply(False, False, {}, [5])["comment"] == "Configuration failed: Cannot read SQL Server configuration"
    assert backend.refused_reads == 1
