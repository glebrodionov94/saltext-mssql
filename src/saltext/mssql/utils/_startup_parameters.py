"""Strict projection of the SQL WMI startup string; never return opaque options."""

import ctypes
import ntpath
import os
import re
import stat
from pathlib import Path

from saltext.mssql.utils import _startup
from saltext.mssql.utils._connection import _local_server
from saltext.mssql.utils._discovery import validate_instance_id

FILES = {"-d": "master_data", "-l": "master_log", "-e": "error_log"}
ACTIVE = """SELECT @@SERVICENAME AS service,
    CAST(SERVERPROPERTY('ComputerNamePhysicalNetBIOS') AS nvarchar(128)) AS host,
    CAST(SERVERPROPERTY('ErrorLogFileName') AS nvarchar(4000)) AS error_log,
    (SELECT physical_name FROM master.sys.database_files WHERE file_id=1 AND type=0) AS master_data,
    (SELECT physical_name FROM master.sys.database_files WHERE file_id=2 AND type=1) AS master_log"""


def service(instance, caps):
    name = instance["name"]
    _local_server(name)
    validate_instance_id(instance["instance_id"])
    expected = "MSSQLSERVER" if name.upper() == "MSSQLSERVER" else "MSSQL$" + name
    if (instance["service_name"].upper() != expected.upper()
            or caps["service"].upper() != name.upper()
            or not caps["host"] or caps["host"].upper() != os.environ["COMPUTERNAME"].upper()):
        raise ValueError("Cannot verify local SQL service identity")
    return expected


def _check_file(path):
    target = Path(path)
    if ctypes.windll.kernel32.GetDriveTypeW(target.anchor) != 3:
        raise ValueError("Require fixed local storage")
    for component in (*reversed(target.parents), target):
        info = component.lstat()
        if info.st_file_attributes & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_OFFLINE):
            raise ValueError("Unsafe startup storage")
        if component != target and not stat.S_ISDIR(info.st_mode):
            raise ValueError("Invalid parent directory")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size <= 0:
        raise ValueError("Require a nonempty regular file without hard links")


def _path(value, active):
    if value.startswith('"') and value.endswith('"'):
        value = value[1:-1]
    if (not re.fullmatch(r'[a-zA-Z]:\\[^/:*?"<>|;%\x00-\x1f]+', value)
            or len(value.encode("utf-16le")) >= 520 or ntpath.normcase(value) != ntpath.normcase(active)):
        raise ValueError("Require the active absolute local file")
    for part in value[3:].split("\\"):
        if (not part or part.endswith((".", " ")) or re.fullmatch(
                r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9\xb9\xb2\xb3]",
                part.split(".")[0].rstrip(), flags=re.I)):
            raise ValueError("Unsafe file component")
    _check_file(value)
    return value


def inspect(raw, active):
    entries = raw.removesuffix(";").split(";")
    paths = {}
    internal = []
    for item in entries:
        if (not re.fullmatch(r"-[a-zA-Z][^\x00-\x1f]*", item) or item != item.strip()
                or re.search(r"\s[-/]", item) or item.count('"') % 2):
            raise ValueError("Ambiguous startup argument")
        key = item[:2]
        if key.lower() in FILES:
            if key not in FILES or FILES[key] in paths:
                raise ValueError("Ambiguous startup file")
            field = FILES[key]
            paths[field] = _path(item[2:], active[field])
            suffix = ntpath.splitext(paths[field])[1].lower()
            if ((key == "-d" and suffix != ".mdf") or (key == "-l" and suffix != ".ldf")
                    or (key == "-e" and suffix in (".mdf", ".ndf", ".ldf"))):
                raise ValueError("File extension does not match startup file role")
        elif key in ("-T", "-t"):
            if not re.fullmatch(r"[1-9][0-9]{0,9}", item[2:]) or int(item[2:]) > 2147483647:
                raise ValueError("Invalid trace flag")
            if key == "-t":
                internal.append(int(item[2:]))
    flags = _startup.flags(raw)
    if (len(set(map(ntpath.normcase, paths.values()))) != len(FILES)
            or len(set(internal)) != len(internal)
            or len(flags) != sum(item.startswith("-T") for item in entries)):
        raise ValueError("Missing or duplicate startup parameters")
    return dict(paths, trace_flags=flags, internal_trace_flags=sorted(internal))


class Refusal(ValueError):
    """Safe user-facing request validation error."""


def plan(raw, current, trace_flags, internal_trace_flags, allow_remove):
    if trace_flags is None and internal_trace_flags is None:
        raise Refusal("Specify trace_flags or internal_trace_flags")
    if type(allow_remove) is not bool:
        raise Refusal("allow_remove must be a boolean")
    additions = []
    removals = set()
    changes = {}
    for key, prefix, values in (("trace_flags", "-T", trace_flags),
                                ("internal_trace_flags", "-t", internal_trace_flags)):
        if values is None:
            continue
        try:
            desired = set() if values == [] else _startup._numbers(values)
        except ValueError as exc:
            raise Refusal(str(exc)) from exc
        if len(desired) != len(values):
            raise Refusal("Duplicate startup flag")
        old = set(current[key])
        if old != desired:
            changes[key] = {"old": sorted(old), "new": sorted(desired)}
            removals.update(f"{prefix}{n}" for n in old - desired)
            additions.extend(f"{prefix}{n}" for n in sorted(desired - old))
    if removals and not allow_remove:
        raise Refusal("Removing startup flags requires allow_remove=True")
    kept = [item for item in raw.removesuffix(";").split(";") if item not in removals]
    return ";".join(kept + additions) + (";" if raw.endswith(";") else ""), changes
