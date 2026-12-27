"""Check local qualify.py reports against one approved wheel and lane list."""

import argparse
import json
import re
from collections import Counter
from pathlib import Path

# Standalone under python -P: do not import the driver or the installed wheel.
LANES = (
    "windows",
    "sql",
    "limited",
    "limited-sql",
    "service-down",
    "driver-missing",
    "timeout",
    "statement-timeout",
    "database",
)
MAX_BYTES = 65536
YEARS = {"14": 2017, "15": 2019, "16": 2022, "17": 2025}
EDITIONS = ("standard", "enterprise", "developer", "express", "web", "evaluation")
ENVIRONMENT = (
    "year",
    "build",
    "edition",
    "instance",
    "side_by_side",
    "driver",
    "trust_lab_certificate",
)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid qualification plan or arguments. See --help.\n")


def unique_fields(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError
    return row


def reject_constant(_value):
    raise ValueError


def read_report(path):
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            return {}
        row = json.loads(
            data.decode("utf-8-sig"), object_pairs_hook=unique_fields, parse_constant=reject_constant
        )
    except (OSError, ValueError, RecursionError):
        return {}
    return row if isinstance(row, dict) else {}


def valid_evidence(row):
    lane = row["lane"]
    build = row.get("build")
    version = row.get("driver_file_version")
    if not isinstance(build, str) or not re.fullmatch(r"1[4-7](?:\.[0-9]{1,5}){3}", build):
        return False
    if lane == "driver-missing":
        if "driver_file_version" in row:
            return False
    elif not isinstance(version, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){3}", version):
        return False
    if lane == "database" and row.get("cleanup") != "verified":
        return False
    if lane == "service-down" and (
        row.get("service_state") != "stopped"
        or row.get("transport") != "shared-memory"
        or row.get("sqlstate") not in ("08001", "HYT00", "HYT01")
        or type(row.get("writes")) is not int
        or row["writes"] != 0
    ):
        return False
    if lane == "statement-timeout" and (
        row.get("sqlstate") not in ("HYT00", "S1T00") or row.get("recovery") != "verified"
    ):
        return False
    return (
        row.get("stage") == "complete"
        and type(row.get("year")) is int
        and row["year"] == YEARS[build.partition(".")[0]]
        and row.get("edition") in EDITIONS
        and row.get("instance") in ("default", "named")
        and type(row.get("side_by_side")) is bool
        and row.get("driver") in ("17", "18")
        and type(row.get("trust_lab_certificate")) is bool
    )


def result(row):
    lane = row.get("lane")
    status = row.get("status")
    executed = row.get("executed")
    item = {"lane": lane if lane in LANES else None, "status": "invalid", "executed": 0}
    if lane not in LANES or type(executed) is not int:
        return item
    if status in ("unavailable", "skipped", "failed") and executed == 0:
        item["status"] = status
    elif status == "passed" and executed == 1 and valid_evidence(row):
        item.update(status="passed", executed=1)
    return item


def summarize(required, pin, paths):
    results = []
    issues = set()
    environments = set()
    versions = set()
    for path in paths:
        row = read_report(path)
        item = result(row)
        results.append(item)
        if item["status"] != "passed":
            issues.add("invalid-report" if item["status"] == "invalid" else "incomplete-run")
            continue
        if row.get("sha256") != pin:
            issues.add("pin-mismatch")
        environments.add(tuple(row[key] for key in ENVIRONMENT))
        if "driver_file_version" in row:
            versions.add(row["driver_file_version"])
    if len(environments) > 1 or len(versions) > 1:
        issues.add("environment-mismatch")
    counts = Counter(item["lane"] for item in results if item["lane"])
    missing = sorted(set(required) - counts.keys())
    unexpected = sorted(counts.keys() - set(required))
    duplicates = sorted(lane for lane, count in counts.items() if count > 1)
    return {
        "complete": bool(results) and not (missing or unexpected or duplicates or issues),
        "issues": sorted(issues),
        "missing": missing,
        "duplicates": duplicates,
        "unexpected": unexpected,
        "results": results,
    }


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--require", required=True, help="comma-separated lane names")
    parser.add_argument("reports", nargs="*", type=Path)
    args = parser.parse_args(argv)
    required = args.require.split(",")
    if len(set(required)) != len(required) or not set(required) <= set(LANES):
        parser.error("invalid lanes")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", args.sha256):
        parser.error("invalid pin")
    summary = summarize(required, args.sha256.lower(), args.reports)
    print(json.dumps(summary, sort_keys=True))
    return 0 if summary["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
