"""Offline regression tests for the Windows distribution checks."""

import importlib
import tarfile
from pathlib import Path
from zipfile import ZipFile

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


@pytest.mark.parametrize(
    "member",
    ["pkg-1/README.md", "other/README.md", "pkg-1/../README.md", "pkg-1/readme.md"],
)
def test_ambiguous_sdist(checker, tmp_path, monkeypatch, member):
    """Never collapse duplicate or foreign members into a valid-looking payload."""
    monkeypatch.setattr(checker, "ROOT", tmp_path)
    wheel = tmp_path / "pkg-1-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        archive.writestr("pkg-1.dist-info/LICENSE", b"")
        archive.writestr("pkg-1.dist-info/NOTICE", b"")
        archive.writestr("saltext/mssql/version.py", b"")
    sdist = tmp_path / "pkg-1.tar.gz"
    with tarfile.open(sdist, "w:gz") as archive:
        for path in (
            "pyproject.toml",
            "README.md",
            "LICENSE",
            "NOTICE",
            "PKG-INFO",
            "src/saltext/mssql/version.py",
        ):
            archive.addfile(tarfile.TarInfo("pkg-1/" + path))
        archive.addfile(tarfile.TarInfo(member))
    with pytest.raises(SystemExit, match="sdist member"):
        checker.check_payload(wheel, sdist)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('platforms = ["Windows"]', 'platforms = ["any"]'),
        (
            '"Operating System :: Microsoft :: Windows",',
            '"Operating System :: Microsoft :: Windows", "Operating System :: OS Independent",',
        ),
    ],
)
def test_windows_only_source(checker, tmp_path, monkeypatch, old, new):
    answers = ".copier-answers.yml"
    (tmp_path / answers).write_bytes((ROOT / answers).read_bytes())
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert old in project
    (tmp_path / "pyproject.toml").write_text(project.replace(old, new), encoding="utf-8")
    monkeypatch.setattr(checker, "ROOT", tmp_path)
    with pytest.raises(SystemExit, match="Windows"):
        checker.check_source()
