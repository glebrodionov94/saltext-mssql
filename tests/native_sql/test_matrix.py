"""Offline multi-environment coverage, using the native lane producer fixture."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from . import summarize
from .test_summarize import PIN
from .test_summarize import report


def profile(*lanes, **changes):
    row = report(lanes[0])
    target = {key: row[key] for key in summarize.ENVIRONMENT}
    if "driver_file_version" in row:
        target["driver_file_version"] = row["driver_file_version"]
    return {**target, "require": list(lanes), **changes}


def invoke(tmp_path, targets, *rows, code=1, options=()):
    plan = tmp_path / "private-plan.json"
    plan.write_text(json.dumps({"targets": targets}), encoding="utf-8-sig")
    script = Path(__file__).with_name("matrix.py")
    args = [sys.executable, "-B", "-P", str(script), "--sha256", PIN, "--plan", plan, *options]
    for number, (index, row) in enumerate(rows):
        path = tmp_path / f"private-{number}.json"
        if row is not None:
            path.write_bytes(row if isinstance(row, bytes) else json.dumps(row).encode())
        args.extend(["--report", str(index), path])
    proc = subprocess.run(args, capture_output=True, text=True, check=False)
    assert proc.returncode == code, (proc.stdout, proc.stderr)
    assert "private-" not in proc.stdout + proc.stderr
    if code == 2:
        assert not proc.stdout
        return None
    assert not proc.stderr
    result = json.loads(proc.stdout)
    assert result["complete"] is (code == 0)
    return result


def test_exact_profiles_across_versions(tmp_path):
    targets = []
    rows = []
    for index, (major, year) in enumerate(summarize.YEARS.items()):
        changes = dict(year=year, build=f"{major}.0.1000.1", instance="named", side_by_side=True)
        targets.append(profile("windows", "database", **changes))
        for lane in ("database", "windows"):
            rows.append((index, dict(report(lane), secret="private-value", **changes)))
    result = invoke(tmp_path, targets, *rows, code=0, options=["--require-all-years"])
    assert result["windows_years"] == [2017, 2019, 2022, 2025]
    assert result["targets"][0]["lanes"] == {"windows": "passed", "database": "passed"}


@pytest.mark.parametrize(
    "change",
    [
        {"sha256": "b" * 64},
        {"year": 2022, "build": "16.0.1000.1"},
        {"build": "15.0.2000.6"},
        {"edition": "developer"},
        {"instance": "named"},
        {"side_by_side": True},
        {"driver": "18"},
        {"driver_file_version": "2017.1.1.1"},
        {"trust_lab_certificate": True},
        {"executed": True},
        {"stage": "private-stage"},
    ],
)
def test_no_cross_credit(tmp_path, change):
    row = dict(report("windows"), **change)
    result = invoke(tmp_path, [profile("windows")], (0, row))
    assert result["windows_years"] == []
    assert result["targets"][0]["lanes"]["windows"] == "invalid"


def test_early_failure_and_declared_gaps(tmp_path):
    target = profile(
        "sql", "windows", "database", "limited", "limited-sql", unsupported=["limited"]
    )
    rows = [
        (0, dict(lane=lane, status=status, executed=0, error="private-text"))
        for lane, status in [("sql", "failed"), ("windows", "skipped"), ("database", "unavailable")]
    ]
    result = invoke(tmp_path, [target], *rows)
    assert result["targets"][0]["lanes"] == {
        "sql": "failed",
        "windows": "skipped",
        "database": "unavailable",
        "limited": "unsupported",
        "limited-sql": "missing",
    }


def test_negative_case_is_not_installed_driver_coverage(tmp_path):
    target = profile("driver-missing")
    result = invoke(tmp_path, [target], (0, report("driver-missing")), code=0)
    assert result["windows_years"] == []
    assert "driver_file_version" not in result["targets"][0]["profile"]


@pytest.mark.parametrize("extra", [None, b'{"lane":"sql","lane":"windows"}', report("sql")])
def test_unexpected_report_blocks_complete(tmp_path, extra):
    result = invoke(tmp_path, [profile("windows")], (0, report("windows")), (0, extra))
    assert result["targets"][0]["issues"]


def test_duplicate_never_masks_failure(tmp_path):
    failure = dict(lane="windows", status="failed", executed=0)
    result = invoke(tmp_path, [profile("windows")], (0, failure), (0, report("windows")))
    assert not result["windows_years"]
    assert result["targets"][0]["lanes"]["windows"] == "duplicate"


@pytest.mark.parametrize(
    "targets",
    [
        [],
        [profile("windows"), profile("sql")],
        [profile("windows", "windows")],
        [profile("windows", "driver-missing")],
        [profile("windows", unsupported=["database"])],
        [profile("windows", host="private-name")],
        [profile("windows", year=2019.0)],
        [profile("windows", edition="private-edition")],
        [profile("windows", driver_file_version=None)],
        [profile("windows", side_by_side=1)],
        [profile("windows", require=[])],
        [profile("windows", require=[["private-value"]])],
    ],
)
def test_reject_bad_plan(tmp_path, targets):
    invoke(tmp_path, targets, code=2)


def test_unknown_target_index(tmp_path):
    invoke(tmp_path, [profile("windows")], ("private-index", report("windows")), code=2)


@pytest.mark.parametrize("lane", ["database", "statement-timeout"])
def test_lane_specific_evidence(tmp_path, lane):
    row = dict(report(lane), cleanup="private-value", recovery="private-value")
    result = invoke(tmp_path, [profile(lane)], (0, row))
    assert result["targets"][0]["lanes"][lane] == "invalid"


def test_year_gate_rejects_subset(tmp_path):
    row = report("windows")
    result = invoke(tmp_path, [profile("windows")], (0, row), options=["--require-all-years"])
    assert result["missing_windows_years"] == [2017, 2022, 2025]


@pytest.mark.parametrize(
    "options",
    [["--sha256", PIN], ["--plan", "private-path"], ["--report", "0", "//private-path/a"]],
)
def test_ambiguous_or_nonlocal_arguments(tmp_path, options):
    invoke(tmp_path, [profile("windows")], code=2, options=options)
