"""Validate a non-consuming Towncrier draft, or migrate legacy changelog paths."""

import argparse
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
TRACKER = PROJECT["project"]["urls"]["Tracker"]
CATEGORIES = {entry["directory"] for entry in PROJECT["tool"]["towncrier"]["type"]}


def fragment_id(name):
    """Accept only root-level issue or unlinked Markdown fragments."""
    match = re.fullmatch(r"([1-9][0-9]*|\+[a-z0-9-]+)\.([a-z]+)\.md", name)
    if not match or match[2] not in CATEGORIES:
        raise ValueError(f"Invalid fragment: {name}")
    return match[1]


def migrate(folder):
    """Return old -> new paths relative to changelog/; leave root fragments alone."""
    moves = {}
    for category in ("added", "fixed"):
        for path in sorted((folder / category).glob("*.md")):
            source = path.relative_to(folder).as_posix()
            issue = "1" if source == "added/1.feature.md" else path.stem
            target = f"{issue}.{category}.md"
            fragment_id(target)
            if target in moves.values() or (folder / target).exists():
                raise ValueError(f"Conflicting fragment: {target}")
            moves[source] = target
    for source, target in moves.items():
        (folder / source).rename(folder / target)
    return moves


def check(folder, draft):
    """Require every note and its exact issue link in the same draft bullet."""
    bullets = [" ".join(item.split()) for item in re.findall(r"^- (.*(?:\n  .*)*)", draft, re.M)]
    paths = sorted(folder.rglob("*.md"))
    for path in paths:
        text = " ".join(path.read_text(encoding="utf-8").split())
        issue = fragment_id(path.relative_to(folder).as_posix())
        if issue.startswith("+"):
            found = text in bullets
        else:
            link = f"[#{issue}]({TRACKER}/{issue})"
            found = any(
                link in item[len(text) + 1 :].split(", ")
                for item in bullets
                if item.startswith(text + " ")
            )
        if not text or not found:
            raise ValueError(f"Draft missing note or issue link: {path.name}")
    return len(paths)


def render():
    """Use Towncrier without writing CHANGELOG.md or consuming any fragments."""
    return subprocess.check_output(
        [sys.executable, "-X", "utf8", "-m", "towncrier", "build", "--draft", "--version", "0.0.0"],
        cwd=ROOT,
        encoding="utf-8",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--migrate", action="store_true", help="move legacy notes; print JSON")
    if parser.parse_args().migrate:
        print(json.dumps(migrate(ROOT / "changelog"), indent=2))
    else:
        print(f"Verified {check(ROOT / 'changelog', render())} changelog fragments")
