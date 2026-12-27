"""Check SqlServerDsc evidence locally without importing Salt or connecting to SQL."""

import ast
import csv
import hashlib
import io
import json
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
    if not name.startswith(folder + "/") or ".." in Path(name).parts or "\\" in name:
        raise ValueError(f"broken evidence: {name}")
    path = (ROOT / name).resolve()
    if (
        not path.is_relative_to(ROOT / folder)
        or path.relative_to(ROOT).as_posix() != name
        or path.suffix != suffix
        or not path.is_file()
        or not path.stat().st_size
    ):
        raise ValueError(f"broken evidence: {name}")
    return path


def test_functions(body):
    for node in body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not node.name.startswith("test_"):
            continue
        decorators = [d.func if isinstance(d, ast.Call) else d for d in node.decorator_list]
        if not any(ast.unparse(d) in {"fixture", "pytest.fixture"} for d in decorators):
            yield node.name


@lru_cache(maxsize=128)
def names(source):
    body = ast.parse(source).body
    counts = Counter(test_functions(body))
    for node in body:
        if not isinstance(node, ast.ClassDef):
            continue
        if node.name.startswith("Test") or any(
            ast.unparse(base) in {"TestCase", "unittest.TestCase"} for base in node.bases
        ):
            for method in test_functions(node.body):
                counts[method] += 1
                counts[f"{node.name}::{method}"] += 1
    return counts


@lru_cache(maxsize=128)
def exports(source):
    body = ast.parse(source).body
    metadata = {}
    for node in body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                key = getattr(target, "id", None)
                if key in {"__virtualname__", "__load__", "__func_alias__"}:
                    metadata[key] = ast.literal_eval(node.value)
    module = metadata.get("__virtualname__")
    if not module:
        raise ValueError("missing __virtualname__")
    allowed = metadata.get("__load__")
    aliases = metadata.get("__func_alias__", {})
    return [
        (f"{module}.{aliases.get(node.name, node.name)}", f"({ast.unparse(node.args)})")
        for node in body
        if isinstance(node, ast.FunctionDef)
        and not node.name.startswith("_")
        and (allowed is None or node.name in allowed)
    ]


def unique_signatures(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError(f"duplicate signature key {name}")
        result[name] = value
    return result


def loaders():
    path = ROOT / "tests/loader_checks/signatures.json"
    contract = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_signatures)
    result = {}
    for mode, package in (("e", "modules"), ("s", "states")):
        expected = contract.get(package, {})
        for path in sorted((ROOT / "src/saltext/mssql" / package).glob("win_mssql*_mod.py")):
            for name, signature in exports(path.read_text(encoding="utf-8")):
                key = f"{mode}:{name}"
                if key in result:
                    raise ValueError(f"duplicate loader export {key}")
                result[key] = signature, expected.get(name)
    return result


def validate(row, references, signatures):
    if row.keys() != set(FIELDS) or not all(v and v == v.strip() for v in row.values()):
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
            if name not in signatures:
                raise ValueError(f"unknown loader {name}")
            actual, expected = signatures[name]
            if actual != expected:
                raise ValueError(f"signature mismatch for {name}: {actual} vs {expected!r}")
    if row["test"] != "-":
        path, _, case = row["test"].partition("::")
        file = evidence(path, "tests", ".py")
        matches = names(file.read_text(encoding="utf-8"))[case]
        if not matches:
            raise ValueError(f"broken test: {row['test']}")
        if matches > 1:
            raise ValueError(f"ambiguous test: {row['test']}")
    elif status in {"partial", "implemented", "live-verified"}:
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
        keys = row["follow_up"].split()
        if len(set(keys)) != len(keys):
            raise ValueError("duplicate follow-up")
        for key in keys:
            if key not in references:
                raise ValueError(f"unknown follow-up {key}")
        if status == "gap" and not any(k.isdecimal() and k != "7" for k in keys):
            raise ValueError("gap needs a scoped issue, not just the lab matrix or pending keys")


def check(rows=None, upstream=DOCS / "upstream.tsv", guide=DOCS / "README.md"):
    expected = inventory(upstream)
    readme = guide.read_text(encoding="utf-8")
    if f"https://github.com/dsccommunity/SqlServerDsc/tree/{PIN}" not in readme:
        raise ValueError("missing upstream revision")
    refs = set(re.findall(r"^\| ([a-z-]+) \| pending \| .+", readme, re.M))
    for num, url in re.findall(r"^\| (\d+) \| \[issue\]\(([^)]+)\)", readme, re.M):
        if url != ISSUES + num:
            raise ValueError(f"broken issue URL for {num}")
        if num in refs:
            raise ValueError(f"duplicate issue key {num}")
        refs.add(num)
    signatures = loaders()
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
            validate(row, refs, signatures)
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
    missing = sorted(
        f"{row['kind']}:{row['name']}"
        for row in data
        if row["status"] == "partial" and row["test"] == "-"
    )
    print("partial without test:", " ".join(missing) or "none")
    pending = {
        key
        for row in data
        for key in row["follow_up"].split()
        if key != "-" and not key.isdecimal()
    }
    print("pending issue keys:", *sorted(pending))
