"""Audit a trusted saltext.mssql wheel and sdist against this source tree."""

import argparse
import platform
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from email import message_from_string
from importlib import metadata
from pathlib import Path
from zipfile import ZipFile

import yaml
from check_loaders import ROOT
from check_loaders import install
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import parse_sdist_filename
from packaging.utils import parse_wheel_filename


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def check_os_classifiers(classifiers):
    operating_systems = {c for c in classifiers if c.startswith("Operating System ::")}
    require(
        operating_systems == {"Operating System :: Microsoft :: Windows"},
        "Expected Windows-only OS classifier",
    )


def check_source():
    answers = yaml.safe_load((ROOT / ".copier-answers.yml").read_text(encoding="utf-8"))
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = config["project"]
    require(config["tool"]["setuptools"].get("platforms") == ["Windows"], "Windows platform policy")
    check_os_classifiers(project.get("classifiers", []))
    expected = {
        "_src_path": "https://github.com/salt-extensions/salt-extension-copier",
        "_commit": "0.10.0-225-g2ec3d6f",
        "project_name": "mssql",
        "no_saltext_namespace": False,
        "package_name": "mssql",
        "os_support": ["Windows"],
        "python_requires": "3.11",
        "salt_version": "3006",
        "max_salt_version": "3008",
        "loaders": ["beacon", "grain", "module", "returner", "runner", "state"],
    }
    require(isinstance(answers, dict), "Expected a Copier answers mapping")
    for key, value in expected.items():
        answer = answers.get(key)
        require(type(answer) is type(value) and answer == value, f"Review Copier answer {key}")
    print("Copier template", answers["_commit"])
    require(SpecifierSet(project["requires-python"]) == SpecifierSet(">=3.11"), "Python policy")
    require(
        set(map(Requirement, project["dependencies"]))
        == {Requirement("salt>=3006"), Requirement("pyodbc>=5.2,<6")},
        "Review runtime dependency policy",
    )
    return project


def check_payload(wheel, sdist):
    source = ROOT / "src"
    expected = {
        p.relative_to(source).as_posix(): p.read_bytes()
        for p in (source / "saltext/mssql").rglob("*.py")
    }
    version_file = "saltext/mssql/version.py"
    with ZipFile(wheel) as archive:
        names = archive.namelist()
        require(len(names) == len(set(names)), "Duplicate wheel member")
        for name in ("LICENSE", "NOTICE"):
            require(any(path.endswith("/" + name) for path in names), f"Missing {name}")
        expected[version_file] = archive.read(version_file)
        payload = {
            name: archive.read(name)
            for name in names
            if ".dist-info/" not in name and not name.endswith("/")
        }
        require(payload == expected, "Wheel payload differs from src/saltext/mssql")
    with tarfile.open(sdist) as archive:
        prefix = sdist.name.removesuffix(".tar.gz") + "/"
        members = {}
        seen = set()
        for item in archive:
            if item.isdir() and item.name == prefix[:-1]:
                continue
            name = item.name.removeprefix(prefix)
            require(
                item.name.startswith(prefix)
                and (item.isfile() or item.isdir())
                and "\\" not in name
                and ":" not in name
                and all(part not in ("", ".", "..") for part in name.split("/")),
                f"Invalid sdist member: {item.name}",
            )
            require(name.casefold() not in seen, f"Duplicate sdist member: {name}")
            seen.add(name.casefold())
            if item.isfile():
                members[name] = item
        for name in ("pyproject.toml", "README.md", "LICENSE", "NOTICE", "PKG-INFO"):
            require(name in members, f"Missing {name} in sdist")
        payload = {}
        for name, item in members.items():
            if name.startswith("src/saltext/"):
                stream = archive.extractfile(item)
                if stream is None:
                    raise SystemExit(f"Unreadable sdist member: {name}")
                with stream:
                    payload[name[4:]] = stream.read()
        require(payload == expected, "Sdist Python payload differs from wheel")
    print("Matched package files", len(expected))


def check_platform(artifact, platforms, wheel_metadata, strict):
    # The Windows support policy is separate from the ABI of the pure Python payload.
    tags = message_from_string(wheel_metadata or "").get_all("Tag", [])
    if (
        platforms != ["Windows"]
        or tags != ["py3-none-any"]
        or (artifact.suffix == ".whl" and not artifact.name.endswith("-py3-none-any.whl"))
    ):
        print(
            f"WARNING: {artifact.name}: expected Platform: Windows and py3-none-any, got {platforms}, {tags}"
        )
        require(not strict, "Unresolved platform metadata")


def check_install(artifact, project, version, args):
    with tempfile.TemporaryDirectory(dir=args.work_dir, prefix="package-") as temp:
        work = Path(temp).resolve()
        require(not work.is_relative_to(ROOT), "Use --work-dir outside the checkout")
        env = install(artifact, work, args.deps)
        (dist,) = metadata.distributions(path=[str(work / "site")])
        require(
            dist.name == project["name"] and dist.version == version, "Wrong project or version"
        )
        meta = dist.metadata
        check_platform(
            artifact, meta.get_all("Platform", []), dist.read_text("WHEEL"), args.strict_platform
        )
        check_os_classifiers(meta.get_all("Classifier", []))
        require(
            SpecifierSet(meta["Requires-Python"]) == SpecifierSet(project["requires-python"]),
            "Wrong Python requirement",
        )
        runtime = {
            req
            for req in map(Requirement, dist.requires or [])
            if not req.marker or "extra" not in str(req.marker)
        }
        require(
            runtime == set(map(Requirement, project["dependencies"])),
            f"Unexpected requirements: {runtime}",
        )
        print(
            artifact.name,
            "Platform:",
            meta.get_all("Platform", []),
            "runtime:",
            sorted(map(str, runtime)),
        )
        subprocess.run([sys.executable, "-c", PROBE, version], env=env, cwd=work, check=True)


PROBE = """
import sys
from pathlib import Path
from importlib.metadata import distribution
import pyodbc, salt.version
site = Path.cwd() / 'site'
dist = distribution('saltext.mssql')
(entry,) = [ep for ep in dist.entry_points if ep.group == 'salt.loader']
if dist.locate_file('').resolve() != site or (entry.name, entry.value) != ('saltext.mssql', 'saltext.mssql'):
    raise SystemExit('Wrong distribution or loader entry point')
package = entry.load()
if package.PACKAGE_ROOT != site / 'saltext/mssql' or package.__version__ != sys.argv[1]:
    raise SystemExit('Wrong import origin or version')
print('Private import OK, Salt', salt.version.__version__, 'pyodbc', pyodbc.version)
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path, help="directory containing exactly one wheel and sdist")
    parser.add_argument("--work-dir", type=Path)
    parser.add_argument("--deps", type=Path, action="append", default=[])
    parser.add_argument(
        "--strict-platform", action="store_true", help="Require Platform: Windows and py3-none-any"
    )
    args = parser.parse_args()
    print(platform.platform(), "Python", platform.python_version())
    for name in ("pip", "build", "setuptools", "setuptools-scm", "wheel", "packaging"):
        print(name, metadata.version(name))
    project = check_source()
    (wheel,) = args.dist.resolve().glob("*.whl")
    (sdist,) = args.dist.resolve().glob("*.tar.gz")
    name, version, _, _ = parse_wheel_filename(wheel.name)
    require(name == "saltext-mssql", "Unexpected distribution name")
    require((name, version) == parse_sdist_filename(sdist.name), "Artifact versions differ")
    check_payload(wheel, sdist)
    for path in (wheel, sdist):
        check_install(path, project, str(version), args)


if __name__ == "__main__":
    main()
