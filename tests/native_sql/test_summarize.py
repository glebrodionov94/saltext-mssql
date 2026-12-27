"""Exercise the local report format without a wheel, Windows APIs or SQL."""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from . import qualify
from . import summarize

PIN = "a" * 64


def report(lane):
    args = SimpleNamespace(
        lane=lane,
        local_reviewed=True,
        instance="MSSQLSERVER",
        build="15.0.2000.5",
        driver="17",
        trust_lab_certificate=False,
    )
    target = dict(
        name=args.instance,
        service_name="MSSQLSERVER",
        server="localhost",
        instance_id="MSSQL15.MSSQLSERVER",
        endpoints={"shared_memory": True},
        build=args.build,
        edition="Standard Edition",
        service_state="stopped" if lane == "service-down" else "running",
    )
    discovery = dict(
        result=True,
        instances=[target],
        driver_status="available",
        odbc_drivers=[],
        driver_versions={"ODBC Driver 17 for SQL Server": "2017.1.1.0"},
    )

    def scenario(options, row):
        row["sha256"] = PIN
        qualify.environment(options, SimpleNamespace(discover=lambda: discovery), row)
        if lane == "service-down":
            row.update(
                sqlstate="08001", service_state="stopped", transport="shared-memory", writes=0
            )
        if lane == "database":
            row["cleanup"] = "verified"
        if lane == "statement-timeout":
            row.update(sqlstate="HYT00", recovery="verified")
        return True

    row = qualify.run(args, scenario)
    assert row["status"] == "passed"
    return row


def test_local_cli_preserves_distinct_results(tmp_path):
    lanes = (
        "windows",
        "sql",
        "limited",
        "limited-sql",
        "statement-timeout",
        "database",
        "service-down",
    )
    paths = []
    for lane in lanes:
        path = tmp_path / f"private-{lane}.json"
        data = json.dumps(dict(report(lane), secret="private-value"))
        path.write_text(data, encoding="utf-8-sig")
        paths.append(path)
    command = [sys.executable, "-B", "-P", str(Path(__file__).with_name("summarize.py"))]
    result = subprocess.run(
        [*command, "--sha256", PIN, "--require", ",".join(lanes), *paths],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert not result.stderr and "private-" not in result.stdout and "secret" not in result.stdout
    summary = json.loads(result.stdout)
    assert summary["complete"] is True
    assert [row["lane"] for row in summary["results"]] == list(lanes)
    assert all(row["status"] == "passed" and row["executed"] == 1 for row in summary["results"])


def check(tmp_path, required, *rows):
    paths = []
    for number, row in enumerate(rows):
        path = tmp_path / f"private-{number}.json"
        if row is not None:
            path.write_bytes(row if isinstance(row, bytes) else json.dumps(row).encode())
        paths.append(path)
    summary = summarize.summarize(required, PIN, paths)
    assert "private-" not in json.dumps(summary)
    return summary


def test_exact_coverage_not_total_count(tmp_path):
    windows = report("windows")
    summary = check(tmp_path, ["windows", "sql"], windows, windows)
    assert not summary["complete"]
    assert summary["duplicates"] == ["windows"] and summary["missing"] == ["sql"]
    assert len(summary["results"]) == 2
    assert not check(tmp_path, ["windows"], windows, report("sql"))["complete"]
    assert check(tmp_path, ["windows"])["missing"] == ["windows"]


@pytest.mark.parametrize("status", ["failed", "unavailable", "skipped"])
def test_early_failure_is_not_missing(tmp_path, status):
    row = dict(lane="sql", status=status, executed=0, stage="gate", error="private-info")
    summary = check(tmp_path, ["windows", "sql"], report("windows"), row)
    assert not summary["complete"] and not summary["missing"]
    assert [item["status"] for item in summary["results"]] == ["passed", status]


@pytest.mark.parametrize("value", [0, True, 1.0, "1", 2, None, "private-text"])
def test_only_one_completed_execution_counts(tmp_path, value):
    row = dict(report("sql"), executed=value)
    assert not check(tmp_path, ["sql"], row)["complete"]


@pytest.mark.parametrize(
    "bad",
    [
        None,
        b"private-text",
        b"[]",
        b"\xff",
        b'{"lane":"private-text","lane":"sql"}',
        dict(lane="private-lane", status="private-state", executed="private-text"),
        dict(lane="sql", status="private-state", executed=1, sha256=PIN),
    ],
)
def test_invalid_extra_report_blocks_acceptance_without_echo(tmp_path, bad):
    summary = check(tmp_path, ["windows"], report("windows"), bad)
    assert not summary["complete"] and len(summary["results"]) == 2
    assert summary["results"][1]["status"] == "invalid"


@pytest.mark.parametrize(
    "args",
    [
        ["--require", "windows,windows", "--sha256", PIN],
        ["--require", "private-lane", "--sha256", PIN],
        ["--require", "windows", "--sha256", "private-pin"],
        ["--private-path"],
    ],
)
def test_invalid_plan_does_not_echo_arguments(args, capsys):
    with pytest.raises(SystemExit) as exc:
        summarize.main(args)
    assert exc.value.code == 2
    out, err = capsys.readouterr()
    assert "private-" not in out + err


def test_all_producer_lanes_and_driverless_exception(tmp_path):
    assert set(summarize.LANES) == set(qualify.LANES)
    rows = [report(lane) for lane in qualify.LANES]
    assert check(tmp_path, qualify.LANES, *rows)["complete"]
    assert check(tmp_path, ["driver-missing"], report("driver-missing"))["complete"]


@pytest.mark.parametrize(
    "change",
    [
        {"sha256": "b" * 64},
        {"build": "15.0.2000.6"},
        {"year": 2022, "build": "16.0.1000.6"},
        {"edition": "developer"},
        {"instance": "named"},
        {"side_by_side": True},
        {"driver": "18"},
        {"driver_file_version": "2017.1.1.1"},
        {"trust_lab_certificate": True},
    ],
)
def test_no_cross_environment_or_wheel_credit(tmp_path, change):
    rows = [report("driver-missing"), report("windows"), dict(report("sql"), **change)]
    summary = check(tmp_path, [row["lane"] for row in rows], *rows)
    assert not summary["complete"]
    assert ("pin-mismatch" if "sha256" in change else "environment-mismatch") in summary["issues"]


@pytest.mark.parametrize(
    "lane,change",
    [
        ("windows", {"year": 2022}),
        ("windows", {"year": 2019.0}),
        ("windows", {"stage": "private-stage"}),
        ("windows", {"build": "15.0.private-info"}),
        ("windows", {"build": []}),
        ("windows", {"edition": "private-edition"}),
        ("windows", {"instance": "private-instance"}),
        ("windows", {"driver": 17}),
        ("windows", {"trust_lab_certificate": 0}),
        ("windows", {"side_by_side": 0}),
        ("windows", {"driver_file_version": "private-version"}),
        ("driver-missing", {"driver_file_version": "2017.1.1.0"}),
        ("service-down", {"service_state": "unknown"}),
        ("service-down", {"transport": "tcp"}),
        ("service-down", {"sqlstate": "28000"}),
        ("service-down", {"writes": False}),
        ("service-down", {"writes": 1}),
        ("service-down", {"writes": 0.0}),
        ("statement-timeout", {"sqlstate": "HYT01"}),
        ("statement-timeout", {"recovery": "private-data"}),
        ("database", {"cleanup": "manual-review"}),
    ],
)
def test_single_lane_still_requires_valid_evidence(tmp_path, lane, change):
    assert not check(tmp_path, [lane], dict(report(lane), **change))["complete"]


def test_missing_fields_never_default_to_success(tmp_path):
    for lane in ("database", "statement-timeout", "service-down"):
        row = report(lane)
        for key in row:
            partial = row.copy()
            del partial[key]
            assert not check(tmp_path, [lane], partial)["complete"], key


def test_duplicate_json_keys_cannot_hide_a_failure(tmp_path):
    row = json.dumps(report("sql"))
    duplicate = '{"status":"failed",' + row[1:]
    assert not check(tmp_path, ["sql"], duplicate.encode())["complete"]


@pytest.mark.parametrize(
    "extra", ["NaN", "Infinity", '"' + "x" * 65536 + '"'], ids=["nan", "inf", "oversized"]
)
def test_only_small_json_documents(tmp_path, extra):
    row = json.dumps(report("sql"))
    data = '{"extra":' + extra + "," + row[1:]
    assert not check(tmp_path, ["sql"], data.encode())["complete"]
