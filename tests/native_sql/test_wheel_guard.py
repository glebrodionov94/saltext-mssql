"""Offline wheel checks: no SQL, real imports of the candidate or shared install."""

import hashlib
import sys
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from . import qualify as q
from .test_qualify import options


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    root = tmp_path / "installed"
    wheel = tmp_path / "approved.whl"
    with ZipFile(wheel, "w") as archive:
        for name in ("__init__.py", "modules/win_mssql_mod.py", "states/win_mssql_database_mod.py"):
            source = root / "saltext/mssql" / name
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes(b"raise AssertionError('unexpected import')\n")
            archive.write(source, source.relative_to(root).as_posix())
    metadata = root / "saltext_mssql-1.0.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_bytes(b"Name: saltext.mssql\nVersion: 1.0\n")
    monkeypatch.setattr(sys, "path", [str(root)])
    monkeypatch.setattr(q, "sys", SimpleNamespace(platform="win32", modules={}, pycache_prefix=None))
    args = options(
        lane="database", wheel=wheel, sha256=hashlib.sha256(wheel.read_bytes()).hexdigest()
    )
    args.write_to = q.write_target(args)
    return args, root


def test_exact_installed_sources(candidate):
    args, root = candidate
    assert q.verify_wheel(args) == root / "saltext/mssql"


@pytest.mark.parametrize("change", ["missing", "stale"])
def test_installed_state_must_match(candidate, change):
    args, root = candidate
    state = root / "saltext/mssql/states/win_mssql_database_mod.py"
    if change == "missing":
        state.unlink()
    else:
        state.write_bytes(b"# old build")
    with pytest.raises(q.Refused):
        q.verify_wheel(args)


@pytest.mark.parametrize(
    "extra",
    [
        "mssql/states/old/__init__.py",
        "__init__.py",
        "other/__init__.py",
        "mssql/modules/win_mssql_mod.pyd",
        "mssql/states/__pycache__/win_mssql_database_mod.cpython-311.pyc",
    ],
)
def test_private_install_rejects_unpinned_code(candidate, extra):
    args, root = candidate
    path = root / "saltext" / extra
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"stale")
    with pytest.raises(q.Refused):
        q.verify_wheel(args)


@pytest.mark.parametrize("problem", ["pin", "shadow", "cached", "state", "external_cache"])
def test_write_lane_refuses_before_import(candidate, monkeypatch, problem):
    args, root = candidate
    for key in q.CI_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setitem(sys.modules, "win32api", SimpleNamespace(GetComputerName=lambda: "LAB"))
    if problem == "pin":
        args.sha256 = "0" * 64
        monkeypatch.setattr(q, "distribution", lambda _: pytest.fail("lookup before pin"))
    elif problem == "shadow":
        shadow = root.parent / "checkout"
        package = shadow / "saltext/mssql"
        package.mkdir(parents=True)
        (package / "__init__.py").write_bytes(b"# different checkout")
        sys.path.insert(0, str(shadow))
    elif problem == "external_cache":
        q.sys.pycache_prefix = str(root.parent / "external-cache")
    elif problem == "cached":
        q.sys.modules["saltext.mssql.states.win_mssql_database_mod"] = object()
    else:
        (root / "saltext/mssql/states/old.py").write_bytes(b"# stale")

    original = __import__

    def no_extension(name, *args, **kwargs):
        if name == "pyodbc" or name.startswith("saltext"):
            pytest.fail(f"premature import: {name}")
        return original(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", no_extension)
    assert q.run(args, q.native) == {
        "lane": "database",
        "status": "failed",
        "executed": 0,
        "stage": "wheel",
    }


def test_missing_installed_package(candidate):
    args, root = candidate
    (root / "saltext/mssql").rename(root / "removed")
    with pytest.raises(q.Refused):
        q.verify_wheel(args)


def test_duplicate_wheel_source_is_ambiguous(candidate):
    args, root = candidate
    name = "saltext/mssql/__init__.py"
    with ZipFile(args.wheel, "a") as archive, pytest.warns(UserWarning, match="Duplicate name"):
        archive.write(root / name, name)
    args.sha256 = hashlib.sha256(args.wheel.read_bytes()).hexdigest()
    with pytest.raises(q.Refused):
        q.verify_wheel(args)


def test_verification_does_not_reopen_wheel_after_hashing(candidate, monkeypatch):
    args, root = candidate

    def replace_before_comparison(_):
        name = "saltext/mssql/__init__.py"
        (root / name).write_bytes(b"# different build")
        with ZipFile(args.wheel, "w") as archive:
            for source in root.rglob("*.py"):
                archive.write(source, source.relative_to(root).as_posix())
        return SimpleNamespace(locate_file=lambda _: root)

    monkeypatch.setattr(q, "distribution", replace_before_comparison)
    with pytest.raises(q.Refused):
        q.verify_wheel(args)
