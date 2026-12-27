"""Check the Sphinx reference chain without importing Salt or running examples."""

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
LOADERS = ("modules", "states", "beacons", "grains", "returners", "runners")


def _directives(path, name):
    """Read top-level reST directives and their indented options and entries."""
    prefix = f".. {name}::"
    blocks = []
    body = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        if line.startswith(prefix):
            body = []
            blocks.append((line.removeprefix(prefix).strip(), body))
        elif not line[0].isspace():
            body = None
        elif body is not None:
            body.append(line.strip())
    return blocks


@pytest.mark.parametrize("loader", LOADERS)
def test_reference_index(loader):
    links = [entry for _, body in _directives(DOCS / "index.rst", "toctree") for entry in body]
    assert links.count(f"ref/{loader}/index") == 1

    package = f"saltext.mssql.{loader}"
    source = ROOT / "src/saltext/mssql" / loader
    modules = {p.stem for p in source.glob("*.py") if not p.name.startswith("_")}
    fixture = ROOT / "tests/loader_checks/signatures.json"
    functions = json.loads(fixture.read_text(encoding="utf-8"))[loader]
    assert modules
    assert modules == {f"{function.split('.')[0]}_mod" for function in functions}

    directory = DOCS / "ref" / loader
    index = directory / "index.rst"
    assert {p.name for p in directory.glob("*.rst")} == {"index.rst"} | {
        f"{package}.{module}.rst" for module in modules
    }
    assert _directives(index, "currentmodule") == [(package, [])]
    summaries = _directives(index, "autosummary")
    assert len(summaries) == 1
    target, entries = summaries[0]
    assert not target
    assert entries and entries[0] == ":toctree:"
    assert sorted(entries[1:]) == sorted(modules)


@pytest.mark.parametrize("loader", LOADERS)
def test_reference_pages(loader):
    directory = DOCS / "ref" / loader
    for page in sorted(directory.glob("saltext.*.rst")):
        public_name = page.stem.split(".")[-1].removesuffix("_mod")
        assert page.read_text(encoding="utf-8").splitlines()[0] == f"``{public_name}``", page
        directives = _directives(page, "automodule")
        assert [target for target, _ in directives] == [page.stem], page
        assert ":members:" in directives[0][1], page
