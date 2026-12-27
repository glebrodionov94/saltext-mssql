"""Check SqlServerDsc evidence locally without importing Salt or connecting to SQL."""

import ast
import csv
import hashlib
import io
import re
import sys
from collections import Counter
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs/coverage"
PIN = "e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21"
DIGEST = "6bc9fad65f0028684bc7b79b364abe22f48455f68f77b996eb55814d4027229b"
ISSUES = "https://github.com/glebrodionov94/saltext-mssql/issues/"
FIELDS = "kind name status loaders supported gate difference test doc follow_up live".split()


def inventory(path):
    text = path.read_text(encoding="utf-8")
    if hashlib.sha256(text.encode()).hexdigest() != DIGEST:
        raise ValueError("upstream inventory drift; compare against the pinned zipball")
    return {(r["kind"], r["name"]) for r in csv.DictReader(io.StringIO(text), delimiter="\t")}


def mappings(path):
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream, delimiter="\t", strict=True)
        if reader.fieldnames != FIELDS:
            raise ValueError("invalid ledger header")
        return list(reader)


def evidence(name, folder, suffix):
    path = (ROOT / name).resolve()
    if (not path.is_relative_to(ROOT / folder) or path.suffix != suffix
            or not path.is_file() or not path.stat().st_size):
        raise ValueError(f"broken evidence: {name}")
    return path


@lru_cache(maxsize=None)
def names(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    functions = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            functions.update(n.name for n in node.body if isinstance(n, ast.FunctionDef))
    return functions


@lru_cache(maxsize=None)
def loaders():
    result = set()
    for mode, package in (("e", "modules"), ("s", "states")):
        for path in (ROOT / "src/saltext/mssql" / package).glob("win_mssql*_mod.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            module = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                          and any(getattr(t, "id", None) == "__virtualname__" for t in n.targets))
            for n in tree.body:
                if isinstance(n, ast.FunctionDef) and not n.name.startswith("_"):
                    result.add(f"{mode}:{module}.{n.name}")
    return result


def validate(row, references):
    if None in row or not all(v and v.strip() for v in row.values()):
        raise ValueError("missing or extra field")
    status = row["status"]
    if status not in {"excluded", "gap", "partial", "implemented", "live-verified"}:
        raise ValueError(f"unknown status {status}")
    if row["difference"] == "-" or row["gate"] == "-":
        raise ValueError("state the limits and capability gate")
    evidence(row["doc"], "docs", ".md")
    mapped = status not in {"excluded", "gap"}
    for key in ("loaders", "supported"):
        if (row[key] != "-") != mapped:
            raise ValueError(f"inconsistent {key} for {status}")
    if mapped:
        targets = row["loaders"].split()
        if len(set(targets)) != len(targets):
            raise ValueError("duplicate loader")
        for name in targets:
            if name not in loaders():
                raise ValueError(f"unknown loader {name}")
    if row["test"] != "-":
        path, _, case = row["test"].partition("::")
        if not case.startswith("test_") or case not in names(evidence(path, "tests", ".py")):
            raise ValueError(f"broken test: {row['test']}")
    elif status in {"implemented", "live-verified"}:
        raise ValueError("implementation needs a test")
    if status == "live-verified":
        report = evidence(row["live"], "docs", ".md")
        if not report.is_relative_to(DOCS / "live"):
            raise ValueError("a separate live report is required in docs/coverage/live/")
    elif row["live"] != "-":
        raise ValueError("unexpected live evidence")
    if row["follow_up"] == "-":
        if status in {"partial", "gap"}:
            raise ValueError("missing follow-up")
    else:
        for key in row["follow_up"].split():
            if key not in references:
                raise ValueError(f"unknown follow-up {key}")


def check(rows=None, upstream=DOCS / "upstream.tsv", guide=DOCS / "README.md"):
    expected = inventory(upstream)
    readme = guide.read_text(encoding="utf-8")
    if f"https://github.com/dsccommunity/SqlServerDsc/tree/{PIN}" not in readme:
        raise ValueError("missing upstream revision")
    refs = set(re.findall(r"^\| ([a-z-]+) \| pending \| .+", readme, re.M))
    for num, url in re.findall(r"^\| (\d+) \| \[issue\]\(([^)]+)\)", readme, re.M):
        if url != ISSUES + num:
            raise ValueError(f"broken issue URL for {num}")
        refs.add(num)
    seen = set()
    if rows is None:
        rows = mappings(DOCS / "ledger.tsv")
    for row in rows:
        key = row["kind"], row["name"]
        if key in seen:
            raise ValueError(f"duplicate mapping: {key}")
        if key not in expected:
            raise ValueError(f"unknown mapping: {key}")
        seen.add(key)
        try:
            validate(row, refs)
        except ValueError as exc:
            raise ValueError(f"{key}: {exc}") from exc
    if seen != expected:
        raise ValueError(f"missing mappings: {sorted(expected - seen)}")
    return Counter(kind for kind, _ in seen)


if __name__ == "__main__":
    try:
        data = mappings(DOCS / "ledger.tsv")
        counts = check(data)
    except (OSError, ValueError, csv.Error) as error:
        sys.exit(str(error))
    print(len(data), "entries", sorted(counts.items()))
    print("status", sorted(Counter(row["status"] for row in data).items()))
    print("pending issue keys:", *sorted({key for row in data for key in row["follow_up"].split()
                                         if key != "-" and not key.isdecimal()}))
