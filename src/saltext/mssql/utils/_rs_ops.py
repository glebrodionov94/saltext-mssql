"""Bounded local metadata, never file contents, identities or URLs."""

import os
import stat

from saltext.mssql.utils import _rs_ops_provider as local


def _logs(directory, limit):
    result = {"count": 0, "bytes": 0, "latest_mtime": None, "truncated": False}
    with os.scandir(directory) as entries:
        for index, entry in enumerate(entries):
            if index == limit:
                result["truncated"] = True
                break
            if not entry.name.casefold().endswith(".log"):
                continue
            info = entry.stat(follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                continue
            result["count"] += 1
            result["bytes"] += info.st_size
            if result["latest_mtime"] is None or result["latest_mtime"] < info.st_mtime:
                result["latest_mtime"] = info.st_mtime
    return result


def metadata(name, limit):
    config = local.fixed_path(
        local.value(name + r"\Setup", "RsConfigFilePath"), "rsreportserver.config"
    )
    logs = local.fixed_path(local.value(name + r"\CPE", "ErrorDumpDir"), "LogFiles")
    info = os.stat(config, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError
    return {
        "configuration": {"bytes": info.st_size, "mtime": info.st_mtime},
        "logs": _logs(logs, limit),
    }
