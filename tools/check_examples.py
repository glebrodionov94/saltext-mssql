"""Bind documented CLI calls to Salt signatures offline; never execute the examples.

Run with Salt's Python and the checkout's src directory on PYTHONPATH.
"""

import importlib
import inspect
import json
import re
import shlex
from pathlib import Path

import salt.utils.args

ROOT = Path(__file__).resolve().parents[1]


def bind_command(command, signatures):
    """Return the bound arguments of an extension call, ignoring other Salt modules."""
    program, *tokens = shlex.split(command)
    kind = "runners" if program == "salt-run" else "modules"
    # Only the CLI options used by these examples, not a general shell parser.
    words = []
    tokens = iter(tokens)
    for token in tokens:
        if token == "--local" or token.startswith(("--out=", "--return=")):
            continue
        if token in ("-c", "--out", "--return"):
            if next(tokens, None) is None:
                raise ValueError(f"missing value for {token}")
            continue
        words.append(token)
    if program == "salt":
        words = words[1:]  # skip target
    if not words or not words[0].startswith("win_mssql"):
        return None
    name, *arguments = words
    if (kind, name) not in signatures:
        raise ValueError(f"unknown {kind} function {name}")

    # parse_input silently keeps the last value of a repeated keyword.
    seen = set()
    for token in arguments:
        key, _ = salt.utils.args.parse_kwarg(token)
        if key:
            if key in seen:
                raise ValueError(f"{name}: duplicate keyword {key}")
            seen.add(key)
    args, kwargs = salt.utils.args.parse_input(arguments, condition=False)
    try:
        return signatures[kind, name].bind(*args, **kwargs)
    except TypeError as exc:
        raise ValueError(f"{name}: {exc}") from exc


def check_text(source, text, signatures):
    """Check standalone commands and single-line Markdown code spans."""
    count = 0
    lines = enumerate(text.splitlines(), start=1)
    prefixes = ("salt ", "salt-call ", "salt-run ")
    for number, line in lines:
        line = line.strip()
        if line.startswith(prefixes):
            while line.endswith("\\"):
                _, continuation = next(lines, (None, ""))
                if not continuation.strip():
                    raise ValueError(f"{source}:{number}: incomplete command")
                line = line[:-1] + continuation.strip()
            commands = [line]
        else:
            commands = re.findall(r"`([^`]+)`", line)
        for command in commands:
            if not command.startswith(prefixes) or "win_mssql" not in command:
                continue
            try:
                if bind_command(command, signatures) is not None:
                    count += 1
            except ValueError as exc:
                raise ValueError(f"{source}:{number}: {exc}") from exc
    return count


def loader_contract():
    """Use the installed-loader snapshot as the allowlist, not the text of examples."""
    path = ROOT / "tests/loader_checks/signatures.json"
    contract = json.loads(path.read_text(encoding="utf-8"))
    signatures = {}
    docstrings = {}
    for kind in ("modules", "runners"):
        for path in sorted((ROOT / "src/saltext/mssql" / kind).glob("win_mssql*.py")):
            module = importlib.import_module(f"saltext.mssql.{kind}.{path.stem}")
            docstrings[kind, module.__name__] = inspect.getdoc(module) or ""
            aliases = getattr(module, "__func_alias__", {})
            functions = dict(inspect.getmembers(module, inspect.isfunction))
            exports = getattr(module, "__load__", getattr(module, "__all__", functions))
            for name, function in functions.items():
                if name not in exports:
                    continue
                if function.__module__ != module.__name__ or name.startswith("_"):
                    continue
                public = f"{module.__virtualname__}.{aliases.get(name, name)}"
                if public not in contract[kind]:
                    continue
                signature = inspect.signature(function)
                if str(signature) != contract[kind][public]:
                    raise ValueError(f"{kind} {public}: signature differs from loader snapshot")
                signatures[kind, public] = signature
                docstrings[kind, public] = inspect.getdoc(function) or ""
        for public in contract[kind]:
            if (kind, public) not in signatures:
                raise ValueError(f"{kind} {public}: missing snapshot function")
    return signatures, docstrings


def check_examples():
    """Count bound commands by source, not unique functions or live validations."""
    signatures, docstrings = loader_contract()
    counts = {"README.md": 0, "docs/topics": 0, "modules": 0, "runners": 0}
    for path in [ROOT / "README.md", *sorted((ROOT / "docs/topics").rglob("*.md"))]:
        source = path.relative_to(ROOT).as_posix()
        group = "README.md" if source == "README.md" else "docs/topics"
        counts[group] += check_text(source, path.read_text(encoding="utf-8"), signatures)
    for (kind, name), text in docstrings.items():
        counts[kind] += check_text(f"{kind} {name} docstring", text, signatures)
    return counts


if __name__ == "__main__":
    try:
        checked = check_examples()
    except ValueError as error:
        raise SystemExit(str(error)) from error
    print(f"Bound {sum(checked.values())} CLI examples without execution: {checked}")
