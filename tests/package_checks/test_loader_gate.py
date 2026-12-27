"""Offline regression fixtures for the installed loader gate."""

import importlib
import os
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(name="checker")
def loader_checker(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    return importlib.import_module("check_loaders")


def pytest_report(work, runner="pass", selection="", expected_exit=0):
    """Produce real pytest JUnit records outside the repository configuration."""
    (work / "installed.py").write_text(
        "import pytest\n"
        '@pytest.mark.parametrize("kind", ["modules", "states", "grains", "beacons", "returners"])\n'
        "def test_loader(kind): pass\n"
        f"def test_runner(): {runner}\n"
        "def test_missing_execution_refuses_each_state(): pass\n"
        "def test_master_runner_stream_without_transport(): pass\n"
        "def test_returner(): pass\n"
        "def test_windows_guards(): pass\n"
        "def test_configuration_lifecycle(): pass\n",
        encoding="utf-8",
    )
    (work / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTEST_ADDOPTS="")
    env["PYTHONPATH"] = os.pathsep.join(str(Path(p).resolve()) for p in sys.path if p)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--noconftest",
            "--junitxml=result.xml",
            "-k",
            selection,
            "installed.py",
        ],
        cwd=work,
        env=env,
        capture_output=True,
        check=False,
    )
    assert result.returncode == expected_exit, (result.stdout, result.stderr)
    return work / "result.xml"


@pytest.fixture(scope="module", name="report")
def junit_report(tmp_path_factory):
    return pytest_report(tmp_path_factory.mktemp("junit"))


def test_complete_report(checker, report):
    checker.check_report(report)


@pytest.mark.parametrize(
    ("selection", "status"), [("nothing", 5), ("test_runner", 0), ("not states", 0)]
)
def test_incomplete_collection(checker, tmp_path, selection, status):
    report = pytest_report(tmp_path, selection=selection, expected_exit=status)
    with pytest.raises(SystemExit, match="collection"):
        checker.check_report(report)


@pytest.mark.parametrize(
    ("runner", "status"), [("pytest.skip()", 0), ("pytest.xfail()", 0), ("assert False", 1)]
)
def test_unsuccessful_case(checker, tmp_path, runner, status):
    report = pytest_report(tmp_path, runner=runner, expected_exit=status)
    with pytest.raises(SystemExit, match="without"):
        checker.check_report(report)


@pytest.mark.parametrize("outcome", ["failure", "error", "skipped", "failures", "errors", "skips"])
def test_unsuccessful_report(checker, report, tmp_path, outcome):
    tree = ElementTree.parse(report)
    suite = tree.find("testsuite")
    if outcome in {"failure", "error", "skipped"}:
        ElementTree.SubElement(suite[0], outcome)
    else:
        suite.set("skipped" if outcome == "skips" else outcome, "1")
    path = tmp_path / "failed.xml"
    tree.write(path)
    with pytest.raises(SystemExit, match="without"):
        checker.check_report(path)


@pytest.mark.parametrize("field", ["name", "classname", "tests"])
def test_wrong_collection(checker, report, tmp_path, field):
    tree = ElementTree.parse(report)
    suite = tree.find("testsuite")
    if field == "tests":
        suite.set(field, "0")
    else:
        suite[0].set(field, suite[1].get("name"))
    path = tmp_path / "wrong.xml"
    tree.write(path)
    with pytest.raises(SystemExit, match="collection"):
        checker.check_report(path)


@pytest.mark.parametrize(
    "relative",
    [
        "saltext/mssql/__init__.py",
        "saltext/mssql.py",
        "saltext/__init__.py",
        "saltext.py",
        "saltext_mssql-1.0.dist-info/METADATA",
        "other-1.0.dist-info/entry_points.txt",
        "sitecustomize.py",
    ],
)
def test_contaminated_dependency(checker, tmp_path, relative):
    deps = tmp_path / "deps"
    path = deps / relative
    path.parent.mkdir(parents=True)
    payload = {
        "METADATA": "Name: Saltext-MSSQL\nVersion: 1.0\n",
        "entry_points.txt": "[salt.loader]\nsaltext.mssql = other\n",
    }.get(path.name, "raise AssertionError('must not import')\n")
    if path.name == "entry_points.txt":
        path.with_name("METADATA").write_bytes(b"Name: other\nVersion: 1.0\n")
    path.write_text(payload, encoding="utf-8")
    with pytest.raises(SystemExit, match="dependency"):
        checker.environment(tmp_path, [deps])


def test_checkout_dependency(checker, tmp_path):
    with pytest.raises(SystemExit, match="dependency"):
        checker.environment(tmp_path, [ROOT / "tests"])


def test_clean_dependency(checker, tmp_path, monkeypatch):
    deps = tmp_path / "deps"
    (deps / "saltext/vault").mkdir(parents=True)
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"))
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k test_runner")
    env = checker.environment(tmp_path, [deps])
    assert env["PYTHONPATH"] == str(deps.resolve())
    assert "PYTEST_ADDOPTS" not in env


@pytest.fixture(name="site")
def private_install(tmp_path, monkeypatch):
    root = tmp_path / "site"
    package = root / "saltext/mssql"
    package.mkdir(parents=True)
    (package / "__init__.py").write_bytes(b"raise AssertionError('unexpected import')\n")
    info = root / "saltext_mssql-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_bytes(b"Name: saltext.mssql\nVersion: 1.0\n")
    monkeypatch.setattr(sys, "path", [str(root)])
    for key in list(sys.modules):
        if key == "saltext" or key.startswith("saltext."):
            monkeypatch.delitem(sys.modules, key)
    return root


def test_private_install(checker, site):
    assert checker.check_installed(site).version == "1.0"


@pytest.mark.parametrize("position", [0, 1])
@pytest.mark.parametrize("payload", ["package", "metadata"])
def test_other_installed_copy(checker, site, tmp_path, position, payload):
    other = tmp_path / "host"
    if payload == "package":
        path = other / "saltext/mssql/__init__.py"
        data = b"raise AssertionError('must not import shadow')\n"
    else:
        path = other / "saltext_mssql-2.0.dist-info/METADATA"
        data = b"Name: saltext.mssql\nVersion: 2.0\n"
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    sys.path.insert(position, str(other))
    with pytest.raises(SystemExit, match="dependency"):
        checker.check_installed(site)


def test_preloaded_package(checker, site, monkeypatch):
    monkeypatch.setitem(sys.modules, "saltext.mssql", object())
    with pytest.raises(SystemExit, match="preloaded"):
        checker.check_installed(site)


@pytest.mark.parametrize("metadata_name", ["saltext_mssql", "other"])
def test_stale_dependency_registration(checker, tmp_path, metadata_name):
    info = tmp_path / f"{metadata_name}-1.0.dist-info"
    info.mkdir()
    if metadata_name == "other":
        (info / "METADATA").write_bytes(b"Name: other\nVersion: 1.0\n")
        (info / "entry_points.txt").write_bytes(b"[salt.loader]\nother = saltext.mssql\n")
    with pytest.raises(SystemExit, match="dependency"):
        checker.environment(tmp_path, [tmp_path])


@pytest.mark.parametrize("corruption", ["absent", "duplicate", "wrong_name"])
def test_private_metadata(checker, site, corruption):
    info = site / "saltext_mssql-1.0.dist-info"
    if corruption == "absent":
        info.rename(site / "no_metadata")
    elif corruption == "duplicate":
        (site / "saltext_mssql-2.0.dist-info").mkdir()
    else:
        (info / "METADATA").write_bytes(b"Name: other\nVersion: 1.0\n")
    with pytest.raises(SystemExit, match="distribution"):
        checker.check_installed(site)
