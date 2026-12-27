"""Offline CLI examples: validate call shapes without dispatching Salt jobs."""

import importlib
import inspect
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(name="checker")
def example_checker(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    return importlib.import_module("check_examples")


def test_bind_only_with_salt_arguments(checker):
    def command(name, *, properties, test):
        pytest.fail("must never invoke the documented function")

    signatures = {("modules", "win_mssql.manage"): inspect.signature(command)}
    bound = checker.bind_command(
        "salt 'sql-*' win_mssql.manage 'Job Name' properties='{maxdop: 2}' test=True",
        signatures,
    )
    assert bound.arguments == {"name": "Job Name", "properties": {"maxdop": 2}, "test": True}


@pytest.mark.parametrize(
    ("command", "problem"),
    [
        ("salt-call win_mssql.info", "missing a required argument"),
        ("salt-call win_mssql.info Job typo=True", "unexpected keyword"),
        ("salt-call win_mssql.info Job name=Other", "multiple values"),
        ("salt-call win_mssql.info name=Job name=Other", "duplicate keyword"),
        ("salt-call win_mssql.removed Job", "unknown modules function"),
        ("salt-run win_mssql.info Job", "unknown runners function"),
    ],
)
def test_reject_invalid_bindings(checker, command, problem):
    signatures = {("modules", "win_mssql.info"): inspect.signature(lambda name: None)}
    with pytest.raises(ValueError, match=problem):
        checker.bind_command(command, signatures)


def test_distinguish_loaders_and_cli_options(checker):
    signatures = {
        ("modules", "win_mssql.inventory"): inspect.signature(lambda max_workers: None),
        ("runners", "win_mssql.inventory"): inspect.signature(lambda tgt: None),
    }
    for command in (
        "salt-call --local -c $conf win_mssql.inventory max_workers=1 --out=json",
        "salt '*' win_mssql.inventory max_workers=1 --return win_mssql",
        "salt-run win_mssql.inventory tgt='sql-*'",
    ):
        assert checker.bind_command(command, signatures) is not None
    assert checker.bind_command("salt-call --local sys.doc win_mssql.info", signatures) is None


def test_examples_from_text(checker):
    signatures = {("modules", "win_mssql.info"): inspect.signature(lambda name: None)}
    text = """Check `salt-call win_mssql.info example` or `salt '*' win_mssql.info other`.
Bare `win_mssql.info` is not a call. Neither is `salt-call sys.doc win_mssql.info`.
```bash
salt 'sql-lab' win_mssql.info \\
    name='Reports Database'
```
    salt-call --local win_mssql.info ERP
"""
    assert checker.check_text("guide.md", text, signatures) == 4
    with pytest.raises(ValueError, match=r"guide.md:8: win_mssql.info: .*unexpected keyword"):
        checker.check_text("guide.md", text + "salt-call win_mssql.info ERP typo=True", signatures)


def test_repository_examples(checker):
    counts = checker.check_examples()
    assert counts["README.md"] > 0
    assert counts["docs/topics"] > 0
    assert counts["modules"] > 0
    assert counts["runners"] > 0


def test_function_hidden_by_loader_filter(checker, monkeypatch):
    from saltext.mssql.modules import win_mssql_sizing_mod

    monkeypatch.setattr(win_mssql_sizing_mod, "__load__", ["another_function"])
    with pytest.raises(ValueError, match="win_mssql_sizing.plan: missing snapshot function"):
        checker.loader_contract()


def test_signature_drift(checker, monkeypatch):
    from saltext.mssql.modules import win_mssql_sizing_mod

    monkeypatch.setattr(
        win_mssql_sizing_mod.plan, "__signature__", inspect.Signature(), raising=False
    )
    with pytest.raises(ValueError, match="win_mssql_sizing.plan: signature differs"):
        checker.loader_contract()


def test_bash_media_path_survives_argument_parsing(checker):
    from saltext.mssql.modules import win_mssql_reporting_mod as reporting

    command = next(
        line.strip()
        for line in reporting.install.__doc__.splitlines()
        if "win_mssql_reporting.install " in line
    )
    bound = checker.bind_command(command, checker.loader_contract()[0])
    assert bound.arguments["media_path"] == r"C:\Media\SQLServerReportingServices.exe"


def test_returner_reference_title_matches_installed_contract():
    import json

    fixture = ROOT / "tests/loader_checks/signatures.json"
    (function,) = json.loads(fixture.read_text(encoding="utf-8"))["returners"]
    ref = ROOT / "docs/ref/returners/saltext.mssql.returners.win_mssql_mod.rst"
    assert ref.read_text(encoding="utf-8").splitlines()[0] == f"``{function.split('.')[0]}``"
