"""Install one trusted wheel privately, then run the offline Windows Salt checks."""

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]


def environment(work, deps):
    """Keep the interpreter's Salt installation, not an inherited development checkout."""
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
        PYTHONPATH=os.pathsep.join(str(p.resolve(strict=True)) for p in deps),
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
    return environment(work, [site, *deps])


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
        cases = ElementTree.parse(work / "result.xml").findall(".//testcase")
        if not cases or any(case.find("skipped") is not None for case in cases):
            raise SystemExit("The installed loader suite must run without skips")


if __name__ == "__main__":
    main()
