"""Install one trusted wheel privately, then run the offline Windows Salt checks."""

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from importlib import metadata
from importlib.machinery import PathFinder
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]


def is_mssql(dist):
    return re.sub(r"[-_.]+", "-", dist.metadata.get("Name", "")).lower() == "saltext-mssql"


def check_external(paths):
    """Check every search root, even a second copy hidden by a valid first result."""
    for path in paths:
        namespace = PathFinder.find_spec("saltext", [path])
        if namespace is not None and (
            namespace.loader is not None
            or PathFinder.find_spec("mssql", namespace.submodule_search_locations) is not None
        ):
            raise SystemExit(f"Shadowing saltext dependency: {path}")
    # Metadata discovery indexes the directory name even when METADATA is absent.
    if next(metadata.distributions(name="saltext.mssql", path=paths), None) is not None:
        raise SystemExit("Conflicting saltext.mssql dependency metadata")
    for dist in metadata.distributions(path=paths):
        if is_mssql(dist) or any(
            entry.group == "salt.loader"
            and (entry.name == "saltext.mssql" or entry.module == "saltext.mssql")
            for entry in dist.entry_points
        ):
            raise SystemExit(f"Conflicting saltext.mssql dependency: {dist.locate_file('')}")


def check_installed(site):
    """Verify the child interpreter's real search order before loading the entry point."""
    if any(key == "saltext" or key.startswith("saltext.") for key in sys.modules):
        raise SystemExit("Unexpected preloaded saltext package")
    check_external([path for path in sys.path if Path(path).resolve() != site])
    namespace = PathFinder.find_spec("saltext")
    if namespace is None or namespace.loader is not None:
        raise SystemExit("Expected a saltext namespace package")
    spec = PathFinder.find_spec("saltext.mssql", namespace.submodule_search_locations)
    if (
        not spec
        or not spec.origin
        or Path(spec.origin).resolve() != site / "saltext/mssql/__init__.py"
    ):
        raise SystemExit("Unexpected installed package origin")
    matches = list(metadata.distributions(name="saltext.mssql"))
    if (
        len(matches) != 1
        or not is_mssql(matches[0])
        or Path(matches[0].locate_file("")).resolve() != site
    ):
        raise SystemExit("Expected one private saltext.mssql distribution")
    return matches[0]


def environment(work, deps):
    """Keep the interpreter's Salt installation, not an inherited development checkout."""
    paths = []
    for dep in deps:
        path = dep.resolve(strict=True)
        if (
            not path.is_dir()
            or path.is_relative_to(ROOT)
            or os.pathsep in str(path)
            or PathFinder.find_spec("sitecustomize", [str(path)]) is not None
        ):
            raise SystemExit(f"Invalid external dependency directory: {path}")
        paths.append(str(path))
    check_external(paths)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("SALT_", "PYTHON", "PIP_", "PYTEST_"))
    }
    env.update(
        TEMP=str(work),
        TMP=str(work),
        TMPDIR=str(work),
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        PYTHONPATH=os.pathsep.join(paths),
        PIP_CONFIG_FILE=os.devnull,
        SALT_CONFIG_DIR=str(work / "conf"),
    )
    return env


def install(artifact, work, deps):
    site = work / "site"
    print(artifact.name, "sha256", hashlib.sha256(artifact.read_bytes()).hexdigest(), flush=True)
    env = environment(work, deps)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "--disable-pip-version-check",
            "install",
            "--no-index",
            "--no-cache-dir",
            "--no-build-isolation",
            "--no-deps",
            "--ignore-installed",
            "--no-compile",
            "--target",
            str(site),
            str(artifact),
        ],
        env=env,
        cwd=work,
        check=True,
    )
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(site), env["PYTHONPATH"])))
    return env


# Independent of pytest collection: losing a test must not shrink the expected set.
EXPECTED = {
    "test_loader[modules]",
    "test_loader[states]",
    "test_loader[grains]",
    "test_loader[beacons]",
    "test_loader[returners]",
    "test_runner",
    "test_missing_execution_refuses_each_state",
    "test_master_runner_stream_without_transport",
    "test_returner",
    "test_windows_guards",
    "test_configuration_lifecycle",
}


def check_report(path):
    root = ElementTree.parse(path).getroot()
    suite = root.find("testsuite")
    if root.tag != "testsuites" or len(root) != 1 or suite is None:
        raise SystemExit("Unexpected installed loader collection report")
    cases = suite.findall("testcase")
    names = {case.get("name") for case in cases}
    if (
        names != EXPECTED
        or len(cases) != len(EXPECTED)
        or suite.get("tests") != str(len(EXPECTED))
        or any(case.get("classname") != "installed" for case in cases)
    ):
        raise SystemExit(
            f"Unexpected loader collection: {len(cases)} cases, missing {EXPECTED - names}"
        )
    if any(suite.get(key) != "0" for key in ("errors", "failures", "skipped")) or any(
        item.tag in {"failure", "error", "skipped"} for item in suite.iter()
    ):
        raise SystemExit("The installed loader suite must run without failures, errors or skips")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument(
        "--work-dir", type=Path, help="Private temporary parent outside the checkout"
    )
    parser.add_argument(
        "--deps", type=Path, action="append", default=[], help="Extra dependency path"
    )
    args = parser.parse_args()
    if sys.platform != "win32" or args.wheel.suffix != ".whl" or not args.wheel.is_file():
        parser.error("requires Windows and one local wheel")
    with tempfile.TemporaryDirectory(dir=args.work_dir, prefix="mssql-") as temp:
        work = Path(temp).resolve()
        if work.is_relative_to(ROOT):
            parser.error("choose a --work-dir outside the checkout")
        env = install(args.wheel.resolve(), work, args.deps)
        shutil.copyfile(__file__, work / "check_loaders.py")
        for name in ("installed.py", "signatures.json"):
            shutil.copyfile(ROOT / "tests/loader_checks" / name, work / name)
        # Do not let a parent pytest.ini silently deselect part of this suite.
        (work / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-s",
                "-q",
                "--tb=short",
                "-c",
                "pytest.ini",
                "--noconftest",
                "--junitxml=result.xml",
                "installed.py",
            ],
            cwd=work,
            env=env,
            check=False,
        )
        if result.returncode:
            raise SystemExit(result.returncode)
        check_report(work / "result.xml")


if __name__ == "__main__":
    main()
