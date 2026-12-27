"""Private SQL Server local storage catalog, validation and DDL planner."""

import ctypes
import ntpath
import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path

from saltext.mssql.utils._sql import execute_query
from saltext.mssql.utils._sql import quote_identifier


class Refusal(ValueError):
    """Safe validation error (never driver text)."""


def ident(name):
    if (not isinstance(name, str) or not name.strip() or name.strip() != name
            or any(ord(c) < 32 for c in name) or len(name.encode("utf-16le")) > 256):
        raise Refusal("Invalid database, filegroup or logical file identifier")
    return quote_identifier(name)


def snapshot(conn, name):
    """Read from the target DB, not master (which may report stale sizes)."""
    rows = execute_query(conn, """
        SELECT name, database_id, state_desc, is_read_only, source_database_id,
               CONVERT(nvarchar(36), replica_id) AS replica_id,
               CONVERT(int, SERVERPROPERTY('ProductMajorVersion')) AS major,
               CONVERT(int, SERVERPROPERTY('EngineEdition')) AS engine,
               HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'ALTER') AS has_access
          FROM sys.databases WHERE database_id = DB_ID() AND name = ?
        """, (name,))["rows"]
    if len(rows) != 1 or rows[0]["name"] != name:
        raise Refusal("Cannot resolve exact database identity")
    db = rows[0]
    groups = execute_query(conn, """
        SELECT fg.name, fg.type, fg.is_read_only, fg.is_default,
               CASE WHEN EXISTS (SELECT 1 FROM sys.indexes i WHERE i.data_space_id = fg.data_space_id)
                      OR EXISTS (SELECT 1 FROM sys.destination_data_spaces s
                                 WHERE s.data_space_id = fg.data_space_id)
                      OR EXISTS (SELECT 1 FROM sys.tables t WHERE t.lob_data_space_id = fg.data_space_id)
                    THEN 1 ELSE 0 END AS has_references
          FROM sys.filegroups fg ORDER BY fg.data_space_id
        """)["rows"]
    files = execute_query(conn, """
        SELECT f.file_id, f.name, f.physical_name, f.type_desc, f.state_desc, f.is_read_only,
               g.name AS filegroup_name, f.size, f.max_size, f.growth, f.is_percent_growth,
               FILEPROPERTY(f.name, 'SpaceUsed') AS used_pages
          FROM sys.database_files f
          LEFT JOIN sys.filegroups g ON g.data_space_id = f.data_space_id
         ORDER BY f.file_id
        """)["rows"]
    default = [item["name"] for item in groups if item["is_default"]]
    if len(default) != 1 or not any(f["file_id"] == 1 for f in files):
        raise Refusal("Incomplete file or filegroup catalog")
    normalized = {}
    for row in files:
        growth = row["growth"]
        normalized[row["name"]] = {
            "file_id": row["file_id"], "physical_name": row["physical_name"],
            "type": {"ROWS": "data", "LOG": "log"}.get(row["type_desc"], row["type_desc"]),
            "filegroup": row["filegroup_name"], "size_kb": row["size"] * 8,
            "max_size_kb": "unlimited" if row["max_size"] == -1 else row["max_size"] * 8,
            "growth": f"{growth}%" if row["is_percent_growth"] and growth else f"{growth * 8}KB",
            "state": row["state_desc"], "read_only": row["is_read_only"],
            "used_pages": row["used_pages"],
        }
    return {"database": db, "filegroups": {g["name"]: g for g in groups},
            "default_filegroup": default[0], "files": normalized}


def amount(value, key):
    if not isinstance(value, str):
        raise Refusal(f"{key} requires explicit units")
    value = value.upper()
    if key == "max_size" and value == "UNLIMITED":
        return "unlimited"
    if key == "growth" and re.fullmatch(r"(?:[1-9][0-9]?|100)%", value):
        return value
    match = re.fullmatch(r"([0-9]{1,12})(KB|MB|GB|TB)", value)
    if not match:
        raise Refusal(f"Invalid {key}: use KB, MB, GB, TB or 1-100% for growth")
    size = int(match[1]) * {"KB": 1, "MB": 1024, "GB": 1024**2, "TB": 1024**3}[match[2]]
    if size >= 2**31:
        raise Refusal(f"{key} exceeds the supported integer KB limit; use a smaller value")
    if size % 64 or (not size and key != "growth"):
        raise Refusal(f"{key} must be a multiple of 64KB; only growth may be zero")
    return f"{size}KB" if key == "growth" else size


def file_settings(spec):
    settings = {}
    for field in ("size", "max_size", "growth"):
        if field in spec:
            key = field if field == "growth" else field + "_kb"
            settings[key] = amount(spec[field], field)
    return settings


def clauses(settings):
    parts = []
    for field, value in settings.items():
        token = {"size_kb": "SIZE", "max_size_kb": "MAXSIZE", "growth": "FILEGROWTH"}[field]
        literal = f"{value}KB" if isinstance(value, int) else value.upper()
        parts.append(f"{token} = {literal}")
    return parts


def path_for(value, kind):
    if not isinstance(value, str):
        raise Refusal("New files require a physical_name path")
    value = value.replace("/", "\\")
    if not re.match(r"^[a-zA-Z]:\\", value) or len(value.encode("utf-16le")) >= 520:
        raise Refusal("Require a local drive-qualified path shorter than MAX_PATH")
    parts = value[3:].split("\\")
    for part in parts:
        if (not part or part.endswith((".", " ")) or re.search(r'[<>:"|?*\x00-\x1f]', part)
                or re.fullmatch(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])",
                                part.split(".")[0].rstrip(), flags=re.I)):
            raise Refusal("Unsafe path component or device name")
    extensions = (".ldf",) if kind == "log" else (".ndf", ".mdf")
    if ntpath.splitext(value)[1].lower() not in extensions:
        raise Refusal("Path extension does not match data/log type")
    return value


def check_destination(path):
    """Never create directories, follow junctions or reuse existing files."""
    target = Path(path)
    if os.name != "nt" or ctypes.windll.kernel32.GetDriveTypeW(target.anchor) != 3:
        raise Refusal("Path must be on a fixed local Windows drive")
    try:
        for parent in reversed(target.parents):
            info = parent.lstat()
            if (not stat.S_ISDIR(info.st_mode)
                    or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise Refusal("Path must not traverse a junction or reparse point")
        try:
            target.lstat()
        except FileNotFoundError:
            return
    except OSError as exc:
        raise Refusal("Cannot verify the local path or parent directory") from exc
    raise Refusal("File path is already occupied")


def validated(specs, existing, allowed):
    if specs is None:
        return {}
    if not isinstance(specs, Mapping):
        raise Refusal("Files and filegroups must be name-to-settings mappings")
    names = {name.casefold(): name for name in existing}
    for name, spec in specs.items():
        ident(name)
        if names.setdefault(name.casefold(), name) != name:
            raise Refusal("Conflicting names or case differs from the catalog")
        if not isinstance(spec, Mapping) or spec.keys() - allowed - {"ensure"}:
            raise Refusal(f"Unknown settings for {name}")
        if spec.get("ensure", "present") not in ("present", "absent"):
            raise Refusal("ensure must be present or absent")
        if spec.get("ensure") == "absent" and len(spec) != 1:
            raise Refusal("Absent entries cannot specify other settings")
    return specs


def check_database(db):
    if db["engine"] not in (2, 3, 4) or (db["major"] or 0) < 14:
        raise Refusal("Requires local SQL Server 2017+ Standard, Enterprise family or Express")
    if (db["database_id"] <= 4 or db["state_desc"] != "ONLINE" or db["is_read_only"] != 0
            or db["source_database_id"] is not None or db["replica_id"] is not None):
        raise Refusal("Requires a writable ONLINE user database outside snapshots and AGs")
    if db["has_access"] != 1:
        raise Refusal("Database ALTER permission required")


def writable_group(groups, name):
    ident(name)
    group = groups.get(name)
    if not group or group["type"] != "FG" or group["is_read_only"] != 0:
        raise Refusal(f"Missing, read-only or unsupported filegroup: {name}")


def group_plan(prefix, current, specs, allow_remove):
    groups = dict(current["filegroups"])
    add, drop = [], []
    for name, spec in sorted(specs.items()):
        if spec.get("ensure") == "absent":
            if name not in groups:
                continue
            writable_group(groups, name)
            if (not allow_remove or name.upper() == "PRIMARY" or name == current["default_filegroup"]
                    or groups[name]["has_references"] != 0
                    or any(f["filegroup"] == name for f in current["files"].values())):
                raise Refusal("Remove only empty, non-primary, non-default groups with allow_remove=True")
            del groups[name]
            drop.append((f"drop_group:{name}", {"removed": name},
                         f"{prefix} REMOVE FILEGROUP {ident(name)}"))
        elif name not in groups:
            groups[name] = {"type": "FG", "is_read_only": False}
            add.append((f"add_group:{name}", {"created": name},
                        f"{prefix} ADD FILEGROUP {ident(name)}"))
        else:
            writable_group(groups, name)
    return groups, add, drop


def metadata_only(conn, name, old):
    """Accept zero or one file-header extent only in an unallocated filegroup."""
    pages = old["used_pages"]
    if type(pages) is not int or pages not in (0, 8):
        return False
    # Count all allocation units, including deferred drops, without joining
    # to objects: a missing owner must never hide an allocation.
    sql = """
        SELECT u.allocated_extent_page_count, u.mixed_extent_page_count,
               (SELECT COUNT_BIG(*) FROM sys.allocation_units a
                 WHERE a.data_space_id = f.data_space_id) AS allocation_units,
               HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'VIEW DEFINITION') AS can_view
          FROM sys.dm_db_file_space_usage u
          JOIN sys.database_files f ON f.file_id = u.file_id AND f.data_space_id = u.filegroup_id
          JOIN sys.filegroups g ON g.data_space_id = f.data_space_id
         WHERE u.database_id = DB_ID() AND f.file_id = ? AND f.name = ? AND g.name = ?
           AND FILEPROPERTY(f.name, 'SpaceUsed') = ?
        """
    try:
        params = (old["file_id"], name, old["filegroup"], pages)
        rows = execute_query(conn, sql, params)["rows"]
    except Exception as exc:
        raise Refusal("Cannot verify data file allocations; check catalog and DMV permissions") from exc
    expected = {"allocated_extent_page_count": pages, "mixed_extent_page_count": 0,
                "allocation_units": 0, "can_view": 1}
    return (len(rows) == 1 and rows[0] == expected
            and all(type(value) is int for value in rows[0].values()))


def removable(conn, current, name, old, allow_remove):
    if not allow_remove:
        raise Refusal("Removing files requires allow_remove=True")
    if old["file_id"] == 1:
        raise Refusal("Cannot remove the primary data file")
    if old["type"] == "log":
        rows = execute_query(conn, """
            SELECT MAX(CONVERT(int, vlf_active)) AS active
            FROM sys.dm_db_log_info(DB_ID()) WHERE file_id = ?
            """, (old["file_id"],))["rows"]
        if len(rows) != 1 or rows[0]["active"] != 0:
            raise Refusal("Log file contains active VLFs or activity is unknown")
        return
    group = old["filegroup"]
    if (group.upper() == "PRIMARY" or group == current["default_filegroup"]
            or current["filegroups"][group].get("has_references") != 0
            or any(other != name and f["filegroup"] == group
                   for other, f in current["files"].items())):
        raise Refusal("Remove data files only from dedicated, unreferenced, non-default secondary groups")
    if not metadata_only(conn, name, old):
        raise Refusal("Data file must be empty; implicit shrink or emptying is forbidden")


def check_limits(kind, old, settings):
    size = settings.get("size_kb", old.get("size_kb"))
    maximum = settings.get("max_size_kb", old.get("max_size_kb", "unlimited"))
    if not size or size < old.get("size_kb", 0):
        raise Refusal("New files require size; decreasing an existing size is forbidden")
    if maximum != "unlimited" and maximum < size and (maximum or "size_kb" in settings):
        raise Refusal("Maximum file size cannot be less than the requested or current size")
    growth = settings.get("growth", old.get("growth", "0KB"))
    if maximum not in (0, "unlimited") and growth.endswith("KB") and int(growth[:-2]) > maximum:
        raise Refusal("Fixed growth cannot exceed maximum size")
    if kind == "log" and (size > 2 * 1024**3 or (maximum != "unlimited" and maximum > 2 * 1024**3)):
        raise Refusal("A log file cannot exceed 2TB")
    if kind == "log" and settings.get("max_size_kb") == "unlimited":
        # SQL Server reports the log engine ceiling rather than -1 on some builds.
        if old.get("max_size_kb") == 2 * 1024**3:
            settings.pop("max_size_kb")


def file_plan(conn, prefix, current, groups, specs, allow_remove):
    files = dict(current["files"])
    paths = {ntpath.normcase(f["physical_name"]) for f in files.values()}
    updates, removals = [], []
    for name, spec in sorted(specs.items()):
        old = files.get(name, {})
        if not old and spec.get("ensure") == "absent":
            continue
        kind = spec.get("type", old.get("type", "data"))
        if kind not in ("data", "log") or (old and kind != old["type"]):
            raise Refusal("Require data or log; changing file type is forbidden")
        if old and (old["state"] != "ONLINE" or old["read_only"] != 0):
            raise Refusal("File must be writable and ONLINE")
        group = None
        if kind == "data":
            group = spec.get("filegroup", old.get("filegroup", current["default_filegroup"]))
            writable_group(groups, group)
            if old and group != old["filegroup"]:
                raise Refusal("Changing a file's filegroup is forbidden")
        elif "filegroup" in spec:
            raise Refusal("Log files cannot have filegroups")
        if spec.get("ensure") == "absent":
            removable(conn, current, name, old, allow_remove)
            del files[name]
            removals.append((f"drop_file:{name}", {"removed": old["physical_name"]},
                             f"{prefix} REMOVE FILE {ident(name)}"))
            continue
        settings = file_settings(spec)
        check_limits(kind, old, settings)
        if old:
            if "physical_name" in spec:
                path = path_for(spec["physical_name"], kind)
                if ntpath.normcase(path) != ntpath.normcase(old["physical_name"]):
                    raise Refusal("File path changes are forbidden")
            changed = {k: v for k, v in settings.items() if old[k] != v}
            if changed:
                diff = {k: {"old": old[k], "new": v} for k, v in changed.items()}
                sql = f"{prefix} MODIFY FILE (NAME = {ident(name)}, " + ", ".join(clauses(changed)) + ")"
                updates.append((f"modify:{name}", diff, sql))
            files[name] = {**old, **settings}
        else:
            path = path_for(spec.get("physical_name"), kind)
            if ntpath.normcase(path) in paths:
                raise Refusal("Duplicate file path")
            paths.add(ntpath.normcase(path))
            check_destination(path)
            literal = path.replace("'", "''")
            parts = [f"NAME = {ident(name)}", f"FILENAME = N'{literal}'", *clauses(settings)]
            action = "ADD LOG FILE" if kind == "log" else "ADD FILE"
            sql = f"{prefix} {action} (" + ", ".join(parts) + ")"
            if group:
                sql += f" TO FILEGROUP {ident(group)}"
            files[name] = {"type": kind, "filegroup": group, "physical_name": path, **settings}
            updates.append((f"add_file:{name}", files[name], sql))
    if not any(f["type"] == "log" for f in files.values()):
        raise Refusal("Cannot remove the last transaction log")
    if current["database"]["engine"] == 4:
        limit = 50 if current["database"]["major"] >= 17 else 10
        total = sum(f["size_kb"] for f in files.values() if f["type"] == "data")
        total += sum(current["files"][k]["size_kb"] for k in current["files"] if k not in files
                     and current["files"][k]["type"] == "data")
        if total > limit * 1024**2:
            raise Refusal(f"Express data allocation would exceed {limit}GB before removals")
    return files, updates, removals


def plan(conn, current, files, filegroups, default_filegroup, allow_remove):
    if type(allow_remove) is not bool:
        raise Refusal("allow_remove must be a boolean")
    check_database(current["database"])
    prefix = "ALTER DATABASE " + ident(current["database"]["name"])
    group_specs = validated(filegroups, current["filegroups"], set())
    file_specs = validated(files, current["files"],
                           {"type", "filegroup", "physical_name", "size", "max_size", "growth"})
    groups, add, drop = group_plan(prefix, current, group_specs, allow_remove)
    planned, updates, removals = file_plan(conn, prefix, current, groups, file_specs, allow_remove)
    actions = add + updates
    target = current["default_filegroup"] if default_filegroup is None else default_filegroup
    writable_group(groups, target)
    if not any(f["filegroup"] == target for f in planned.values()):
        raise Refusal("Default group must retain a data file")
    if target != current["default_filegroup"]:
        actions.append(("default_filegroup", {"old": current["default_filegroup"], "new": target},
                        f"{prefix} MODIFY FILEGROUP {ident(target)} DEFAULT"))
    return actions + removals + drop
