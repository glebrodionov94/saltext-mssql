"""Extract names and evidence paths only; read a pinned GitHub zipball from stdin."""

import argparse
import csv
import hashlib
import io
import re
import sys
import zipfile
from pathlib import Path, PurePosixPath

PIN = "e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21"
TARGET = Path(__file__).resolve().parents[2] / "docs/coverage/upstream.tsv"
COMMON = "source/Modules/SqlServerDsc.Common/"
MANIFEST = COMMON + "SqlServerDsc.Common.psd1"


def inventory(archive):
    if archive.comment != PIN.encode():
        raise ValueError(f"expected GitHub zipball for {PIN}")
    root = archive.namelist()[0]
    files = sorted(p[len(root):] for p in archive.namelist() if not p.endswith("/"))

    def read(path):
        return archive.read(root + path).decode("utf-8-sig")

    exports = re.search(r"FunctionsToExport\s*=\s*@\(([^)]*)\)", read(MANIFEST))[1]
    common = {s.lower(): s for s in re.findall(r"'([^']+)'", exports)}
    rows = []
    for path in files:
        name = PurePosixPath(path).stem
        schema = exported = "-"
        example = []
        source = path
        if path.startswith(("source/Public/", COMMON + "Public/")) and path.endswith(".ps1"):
            text = read(path)
            if re.findall(r"(?im)^function\s+([^\s(]+)", text) != [name]:
                raise ValueError(f"review declaration: {path}")
            kind = "common" if path.startswith(COMMON) else "function"
            if kind == "common":
                exported = common.pop(name.lower(), "-")
            if re.search(r"(?im)^\s*\.EXAMPLE\b", text):
                example = ["inline"]
            fields = re.findall(r"(?im)^\s*\.PARAMETER\s+(\w+)", text)
        elif path.startswith("source/Classes/") and path.endswith(".ps1"):
            text = read(path)
            match = re.search(r"(?im)^\s*\[DscResource[^\]]*\]\s*class\s+(\w+)", text)
            if not match:
                continue
            kind, name, schema = "class", match[1], path
            fields = re.findall(r"(?im)^\s*\[DscProperty[^\]]*\](?:\s*(?:#[^\n]*|\[[^\n]+\]))+\s*\$(\w+)", text)
            if len(fields) != len(re.findall(r"(?im)^\s*\[DscProperty", text)):
                raise ValueError(f"review class properties: {path}, {fields}")
        elif path.startswith("source/DSCResources/") and path.endswith(".schema.mof"):
            kind, schema = "mof", path
            text = read(path)
            name = re.search(r'(?i)FriendlyName\s*\(\s*"(\w+)"', text)[1]
            source = path.removesuffix(".schema.mof") + ".psm1"
            if source not in files:
                raise ValueError(f"missing {source}")
            fields = re.findall(r"(?im)\b(\w+)\s*(?:\[\])?\s*;\s*$", text)
        else:
            continue
        if kind in ("class", "mof"):
            example = [p for p in files if p.startswith(f"source/Examples/Resources/{name}/")]
        tests = [p for p in files if p.startswith("tests/") and re.fullmatch(
            rf"(?:DSC_|DSCv3_)?{re.escape(name)}(?:\.Integration)?\.Tests\.ps1",
            PurePosixPath(p).name, re.I)]
        rows.append((kind, name, source, schema, exported, " ".join(tests) or "-",
                     " ".join(example) or "-", " ".join(fields) or "-"))
    for name in common.values():
        rows.append(("manifest", name, MANIFEST, "-", name, "-", "-", "-"))
    output = io.StringIO()
    writer = csv.writer(output, delimiter="\t", lineterminator="\n")
    writer.writerow("kind name source schema common_export tests examples declared_names".split())
    writer.writerows(sorted(rows))
    return output.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="replace the inventory, not the mapping")
    args = parser.parse_args()
    with zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())) as archive:
        text = inventory(archive)
    print(PIN, hashlib.sha256(text.encode()).hexdigest())
    if args.write:
        TARGET.parent.mkdir(parents=True, exist_ok=True)
        TARGET.write_bytes(text.encode())
    elif TARGET.read_text(encoding="utf-8") != text:
        sys.exit("upstream.tsv does not match the pinned archive")


if __name__ == "__main__":
    main()
