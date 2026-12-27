"""Run the offline suite and require every ledger witness to execute and pass."""

import runpy
import sys
from collections import defaultdict
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


class Witnesses:
    """Resolve bare method names only when the collected definition is unique."""

    def __init__(self, references):
        self.references = references
        self.definitions = defaultdict(set)
        self.nodes = defaultdict(set)
        self.passed = set()
        self.rejected = set()

    def pytest_collection_finish(self, session):
        self._record(session.items)

    def pytest_deselected(self, items):
        self._record(items)
        self.rejected.update(item.nodeid for item in items)

    def _record(self, items):
        for item in items:
            definition = item.nodeid.partition("[")[0]
            parts = definition.split("::")
            bare = f"{parts[0]}::{parts[-1]}"
            for key in {definition, bare} & self.references:
                self.definitions[key].add(definition)
                self.nodes[key].add(item.nodeid)

    def pytest_runtest_logreport(self, report):
        if report.outcome != "passed" or hasattr(report, "wasxfail"):
            self.rejected.add(report.nodeid)
        elif report.when == "call":
            self.passed.add(report.nodeid)

    def missing(self):
        eligible = self.passed - self.rejected
        return {
            key
            for key in self.references
            if len(self.definitions[key]) != 1 or not self.nodes[key].issubset(eligible)
        }


def main():
    if Path.cwd().resolve() != ROOT or len(sys.argv) != 1:
        sys.exit("Run python tools/coverage/witnesses.py from the repository root")
    ledger = runpy.run_path(str(ROOT / "tools/coverage/dsc.py"))
    rows = ledger["mappings"](ledger["DOCS"] / "ledger.tsv")
    ledger["check"](rows)
    refs = {row["test"] for row in rows if row["test"] != "-"}
    if not refs:
        sys.exit("Empty ledger evidence set")
    audit = Witnesses(refs)
    suites = ["tests/unit", "tests/native_sql", "tests/qualification", "tests/package_checks"]
    status = pytest.main(["-s", "-q", "--tb=short", *suites], plugins=[audit])
    missing = audit.missing()
    if missing:
        print("Unverified references:", *sorted(missing), sep="\n")
    if status or missing:
        return status or 1
    print(f"Verified {len(refs)} distinct test references across {len(rows)} ledger rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
