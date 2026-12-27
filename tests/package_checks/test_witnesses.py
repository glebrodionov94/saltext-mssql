"""Verify actual pytest outcomes against the SqlServerDsc evidence references."""

import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
REF = "tests/unit/test_demo.py::test_sql"


@pytest.fixture
def witness():
    module = runpy.run_path(str(ROOT / "tools/coverage/witnesses.py"))
    return module["Witnesses"]({REF, REF.replace("::", "::Example::")})


def collect(witness, *ids):
    items = [SimpleNamespace(nodeid=f"{node}[{idx}]") for idx, node in enumerate(ids)]
    witness.pytest_collection_finish(SimpleNamespace(items=items))
    return items


def emit(witness, item, outcome="passed", when="call", **kwargs):
    witness.pytest_runtest_logreport(
        SimpleNamespace(nodeid=item.nodeid, outcome=outcome, when=when, **kwargs)
    )


def test_qualified_and_bare_reference(witness):
    first, second = collect(witness, *([REF.replace("::", "::Example::")] * 2))
    emit(witness, first)
    assert witness.missing() == {REF, REF.replace("::", "::Example::")}
    emit(witness, second)
    assert witness.missing() == set()


@pytest.mark.parametrize("outcome", ["failed", "skipped"])
def test_incomplete_invocation(witness, outcome):
    item = collect(witness, REF)[0]
    emit(witness, item, when="setup")
    emit(witness, item, outcome)
    assert REF in witness.missing()


def test_unexpected_pass_and_missing_collection(witness):
    assert len(witness.missing()) == 2
    item = collect(witness, REF)[0]
    emit(witness, item, wasxfail="known")
    assert REF in witness.missing()


def test_wrong_class_and_ambiguous_bare_name(witness):
    for item in collect(witness, REF, REF.replace("::", "::Different::")):
        emit(witness, item)
    assert len(witness.missing()) == 2


def test_teardown_failure_is_not_evidence(witness):
    item = collect(witness, REF)[0]
    emit(witness, item)
    emit(witness, item, "failed", "teardown")
    assert REF in witness.missing()


def test_deselected_parameter_is_not_evidence(witness):
    item = collect(witness, REF)[0]
    emit(witness, item)
    witness.pytest_deselected([SimpleNamespace(nodeid=f"{REF}[other]")])
    assert REF in witness.missing()
