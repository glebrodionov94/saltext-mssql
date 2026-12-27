"""Offline regression tests for the Windows distribution checks."""

import importlib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(name="checker")
def package_checker(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    return importlib.import_module("check_packages")


@pytest.mark.parametrize(
    ("key", "value"),
    [("_commit", "main"), ("no_saltext_namespace", True), ("project_name", "other")],
)
def test_copier_drift(checker, tmp_path, monkeypatch, key, value):
    answers = yaml.safe_load((ROOT / ".copier-answers.yml").read_text(encoding="utf-8"))
    answers[key] = value
    (tmp_path / ".copier-answers.yml").write_text(yaml.safe_dump(answers), encoding="utf-8")
    (tmp_path / "pyproject.toml").write_bytes((ROOT / "pyproject.toml").read_bytes())
    monkeypatch.setattr(checker, "ROOT", tmp_path)
    with pytest.raises(SystemExit, match=key):
        checker.check_source()


@pytest.mark.parametrize(
    ("wheel_tag", "platforms", "metadata"),
    [
        ("py3-none-any", [], "Tag: py3-none-any"),
        ("py3-none-any", ["Linux"], "Tag: py3-none-any"),
        ("py3-none-any", ["Windows", "any"], "Tag: py3-none-any"),
        ("py2.py3-none-any", ["Windows"], "Tag: py3-none-any"),
        ("cp311-none-any", ["Windows"], "Tag: py3-none-any"),
        ("py3-none-any", ["Windows"], "Tag: py2-none-any"),
        ("py3-none-any", ["Windows"], None),
    ],
)
def test_strict_platform(checker, wheel_tag, platforms, metadata):
    artifact = Path(f"saltext_mssql-1.0-{wheel_tag}.whl")
    with pytest.raises(SystemExit, match="platform metadata"):
        checker.check_platform(artifact, platforms, metadata, strict=True)


def test_legacy_warning(checker, capsys):
    checker.check_platform(
        Path("saltext_mssql-1.0.tar.gz"), ["any"], "Tag: py2-none-any", strict=False
    )
    assert "WARNING" in capsys.readouterr().out
