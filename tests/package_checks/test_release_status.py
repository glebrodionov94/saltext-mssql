"""Offline release policy; synthetic mappings need not match current status counts."""

import json
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def audit():
    return runpy.run_path(str(ROOT / "tools/check_release.py"))


def row(kind, status, follow_up="-"):
    return {
        "kind": kind,
        "name": "Example",
        "status": status,
        "follow_up": follow_up,
        "difference": "Inspection only",
        "gate": "Local only",
        "doc": "docs/example.md",
        "test": "-" if status in {"gap", "excluded"} else "tests/test_demo.py::test_sql",
        "live": "docs/coverage/live/report.md" if status == "live-verified" else "-",
    }


def test_zero_gaps_does_not_mean_complete(audit):
    rows = [row("class", "partial", "7"), row("function", "implemented"), row("common", "excluded")]
    result = audit["coverage"](rows)
    assert result["total"] == 3
    assert result["in_scope"] == result["incomplete_count"] == 2
    assert result["status"]["gap"] == 0
    assert result["distinct_tests"] == 1
    assert result["matrix_only_partial"] == ["class:Example"]
    assert result["incomplete"] == rows[:2]
    assert result["excluded"] == [rows[2]]


def test_shared_follow_ups_and_live_evidence_stay_separate(audit):
    gap = row("function", "gap", "7 21")
    partial = row("common", "partial", "21")
    live = row("mof", "live-verified")
    result = audit["coverage"]([gap, live, partial])
    assert result["incomplete"] == [partial, gap]
    assert result["live_review"] == [live]
    assert result["follow_up_counts"] == {"7": 1, "21": 2}
    assert result["matrix_only_partial"] == []


def test_support_retains_historical_limits_and_release_gates(audit):
    text = (ROOT / "docs/topics/support.md").read_text(encoding="utf-8")
    result = audit["support"](text)
    assert result["sql_years"] == [2017, 2019, 2022, 2025]
    assert {5, 6, 7, 19, 20, 21, 23, 25, 29, 30} <= set(result["gate_issues"])
    assert result["salt_lines"] == [3006, 3007, 3008]
    linked = text.replace("/issues/29)", "/issues/29#issuecomment-123)")
    assert audit["support"](linked)["gate_issues"] == result["gate_issues"]
    with pytest.raises(ValueError, match="gates"):
        audit["support"](linked.replace("/issues/29#issuecomment-123)", "/issues/29#bogus)"))
    assert any("15.0.2000.5" in entry for entry in result["historical_matrix"])
    with pytest.raises(ValueError, match="support"):
        audit["support"](text.replace("2025", "2030"))
    with pytest.raises(ValueError, match="gates"):
        audit["support"](text.replace("/issues/29)", "/issues/999)"))


@pytest.mark.parametrize("status", ["live-verified", "partial", "excluded"])
def test_source_and_even_complete_native_results_cannot_approve_release(audit, status):
    native = {"complete": True, "missing_windows_years": []}
    result = audit["assess"]([row("class", status)], native)
    assert result["ready_for_1_0"] is False
    assert "candidate-review" in result["blockers"]
    assert ("incomplete-rows" in result["blockers"]) == (status == "partial")
    assert ("empty-scope" in result["blockers"]) == (status == "excluded")
    assert "native-matrix" not in result["blockers"]


def test_missing_native_evidence_is_not_a_pass(audit):
    result = audit["assess"]([row("class", "live-verified")], None)
    assert "native-matrix" in result["blockers"]
    assert result["native"] is None


def test_native_plan_requires_all_years_and_does_not_echo_paths(audit, tmp_path):
    target = dict(
        year=2019,
        build="15.0.2000.5",
        driver="17",
        driver_file_version="17.10.5.1",
        edition="standard",
        instance="default",
        side_by_side=False,
        trust_lab_certificate=False,
        require=["windows"],
    )
    pin = "b" * 64
    plan = tmp_path / "private-plan.json"
    plan.write_text(json.dumps({"targets": [target]}), encoding="utf-8")
    result = audit["native_matrix"]([pin, "--plan", str(plan)])
    assert result["sha256"] == pin
    assert not result["complete"]
    assert result["missing_windows_years"] == [2017, 2019, 2022, 2025]
    assert "private-plan" not in json.dumps(result)
    report_path = tmp_path / "private-report.json"
    evidence = dict(
        target, lane="windows", stage="complete", executed=1, status="passed", sha256=pin
    )
    evidence.pop("require")
    report_path.write_text(json.dumps(evidence), encoding="utf-8")
    result = audit["native_matrix"]([pin, "--plan", str(plan), "--report", "0", str(report_path)])
    assert result["windows_years"] == [2019]
    assert result["missing_windows_years"] == [2017, 2022, 2025]
    assert not result["complete"]


def test_strict_cli_rejects_readiness_even_without_gaps(audit, capsys, monkeypatch):
    ledger = audit["LEDGER"]
    monkeypatch.setitem(ledger, "mappings", lambda path: [row("class", "live-verified")])
    validated = []
    monkeypatch.setitem(ledger, "check", validated.extend)
    assert audit["main"](["--require-ready"]) == 1
    assert validated == [row("class", "live-verified")]
    report = json.loads(capsys.readouterr().out)
    assert report["ready_for_1_0"] is False
    assert report["coverage"]["incomplete_count"] == 0
    assert report["upstream_revision"] == ledger["PIN"]


def test_package_declarations_are_not_test_results(audit):
    report = audit["assess"]([row("class", "partial", "7")], None)
    declared = report["declared_requirements"]
    assert declared["requires-python"].replace(" ", "") == ">=3.11"
    assert "salt>=3006" in declared["dependencies"]
    assert "pyodbc>=5.2,<6" in declared["dependencies"]
    assert report["native"] is None


def test_invalid_ledger_cannot_produce_a_report(audit, monkeypatch, capsys):
    def invalid(rows):
        raise ValueError("bad evidence")

    monkeypatch.setitem(audit["LEDGER"], "check", invalid)
    with pytest.raises(SystemExit) as exc:
        audit["main"]([])
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert "bad evidence" in captured.err
    assert not captured.out
