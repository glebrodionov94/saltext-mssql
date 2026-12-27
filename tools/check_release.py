"""Report repository evidence for 1.0 offline. Never authorize publication."""

import argparse
import csv
import io
import json
import re
import runpy
import tomllib
from collections import Counter
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEDGER = runpy.run_path(str(ROOT / "tools/coverage/dsc.py"))
MATRIX = runpy.run_path(str(ROOT / "tests/native_sql/matrix.py"))
REQUIRED_GATES = {1, 5, 6, 7, 19, 20, 21, 23, 25, 29, 30}

STATUSES = ("gap", "partial", "implemented", "live-verified", "excluded")


def coverage(rows):
    """Partition validated rows; even live reports still need candidate review."""
    rows = sorted(rows, key=lambda row: (row["kind"], row["name"]))
    status = Counter(dict.fromkeys(STATUSES, 0))
    status.update(row["status"] for row in rows)
    incomplete = [row for row in rows if row["status"] not in {"excluded", "live-verified"}]
    return {
        "total": len(rows),
        "by_kind": Counter(row["kind"] for row in rows),
        "in_scope": len(rows) - status["excluded"],
        "status": status,
        "distinct_tests": len({row["test"] for row in rows} - {"-"}),
        "incomplete_count": len(incomplete),
        "incomplete": incomplete,
        "follow_up_counts": Counter(
            key for row in incomplete for key in row["follow_up"].split() if key != "-"
        ),
        "matrix_only_partial": [
            f"{row['kind']}:{row['name']}"
            for row in incomplete
            if row["status"] == "partial" and row["follow_up"] == "7"
        ],
        "excluded": [row for row in rows if row["status"] == "excluded"],
        "live_review": [row for row in rows if row["status"] == "live-verified"],
    }


def support(text):
    """Keep the source support matrix separate from candidate results."""
    table = text.partition("## Windows Minion and local Database Engine")[2].split("\n## ")[0]
    matrix = re.findall(r"^\| (?:20\d\d|Any) .+", table, re.M)
    versions = [line.split("|")[1].partition("(")[0] for line in matrix]
    years = sorted({int(year) for cell in versions for year in re.findall(r"20\d\d", cell)})
    if years != sorted(MATRIX["schema"].YEARS.values()):
        raise ValueError("SQL support matrix differs from the native qualification schema")
    gates = text.partition("## Remaining gates for 1.0")[2].split("\n## ")[0]
    issue_link = re.escape(LEDGER["ISSUES"]) + r"(\d+)(?:#issuecomment-\d+)?\)"
    issues = {int(key) for key in re.findall(issue_link, gates)}
    salt = sorted({int(line) for line in re.findall(r"\b30\d\d\b", gates)})
    if not REQUIRED_GATES <= issues or salt != [3006, 3007, 3008]:
        raise ValueError("review missing or changed 1.0 gates in docs/topics/support.md")
    return {
        "historical_matrix": matrix,
        "sql_years": years,
        "salt_lines": salt,
        "gate_issues": sorted(issues),
        "remaining_gates": " ".join(gates.split()),
    }


def assess(rows, native):
    report = coverage(rows)
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    gates = support((ROOT / "docs/topics/support.md").read_text(encoding="utf-8"))
    # Neither a ledger entry nor an all-years plan proves the other release gates.
    blockers = ["candidate-review"]
    if not report["in_scope"]:
        blockers.append("empty-scope")
    if report["incomplete_count"]:
        blockers.append("incomplete-rows")
    if not native or native["complete"] is not True or native["missing_windows_years"]:
        blockers.append("native-matrix")
    return {
        "upstream_revision": LEDGER["PIN"],
        "inventory_sha256": LEDGER["DIGEST"],
        "declared_requirements": {key: project[key] for key in ("requires-python", "dependencies")},
        "coverage": report,
        "support": gates,
        "native": native,
        "blockers": blockers,
        "ready_for_1_0": not blockers,
    }


def native_matrix(args):
    """Use the native CLI's plan, pin, input and report checks without running SQL."""
    if not args or any(arg in {"--help", "-h"} for arg in args):
        raise ValueError("expected --native SHA256 --plan FILE [--report INDEX FILE ...]")
    output = io.StringIO()
    with redirect_stdout(output):
        MATRIX["main"](["--require-all-years", "--sha256", *args])
    return {"sha256": args[0].lower(), **json.loads(output.getvalue())}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--require-ready", action="store_true", help="exit 1 for blocked 1.0")
    parser.add_argument(
        "--native",
        nargs=argparse.REMAINDER,
        help="last: SHA256 --plan FILE [--report INDEX FILE ...] for tests/native_sql/matrix.py",
    )
    args = parser.parse_args(argv)
    try:
        rows = LEDGER["mappings"](LEDGER["DOCS"] / "ledger.tsv")
        LEDGER["check"](rows)
        native = native_matrix(args.native) if args.native is not None else None
        result = assess(rows, native)
    except (OSError, ValueError, csv.Error, SyntaxError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 1 if args.require_ready and not result["ready_for_1_0"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
