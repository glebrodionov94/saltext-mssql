"""Read-only SQL fact selectors and result validation."""

import re
from datetime import datetime

from saltext.mssql.utils import _discovery

CLOCKS = {
    "SYSDATETIME": ("datetime2(7)", "local"),
    "SYSDATETIMEOFFSET": ("datetimeoffset(7)", "offset"),
    "SYSUTCDATETIME": ("datetime2(7)", "utc"),
    "GETDATE": ("datetime", "local"),
    "GETUTCDATE": ("datetime", "utc"),
}


def clock_value(function, value):
    """Keep the seventh decimal digit; Python datetime alone truncates it."""
    sql_type, zone = CLOCKS[function]
    pattern = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    pattern += r"(?:\.[0-9]{1,3})?" if sql_type == "datetime" else r"(?:\.[0-9]{1,7})?"
    if zone == "offset":
        pattern += r"(?:Z|[+-](?:(?:0[0-9]|1[0-3]):[0-5][0-9]|14:00))"
    if not re.fullmatch(pattern, value):
        raise ValueError
    datetime.fromisoformat(value)
    return dict(sql_type=sql_type, zone=zone, value=value + ("Z" if zone == "utc" else ""))


# SQL Server setup flag lifetimes, not licensing or installation detection.
# Mirrors SqlServerDsc e7eef6a for the supported major versions only.
_REMOVED = {
    13: "ADV_SSMS SSMS",
    14: "RS RS_SHP RS_SHPWFE",
    16: (
        "Tools BC CONN DREPLAY_CTLR DREPLAY_CLT SNAC_SDK SDK PolyBaseJava "
        "SQL_INST_MR SQL_INST_MPY SQL_SHARED_MPY SQL_SHARED_MR"
    ),
    17: "DQ DQC MDS",
}
_ADDED = {"PolyBaseJava": 15, "PolyBaseCore": 15, "SQL_INST_JAVA": 15}


def _setup_flags(major):
    flags = {name: major >= since for name, since in _ADDED.items()}
    for removed, names in _REMOVED.items():
        for name in names.split():
            flags[name] = flags.get(name, True) and major < removed
    return flags


def _gate(allowed, reason):
    return {"supported": allowed, "reason": None if allowed else reason}


def feature_report(version, edition, code, *, registry=False):
    """Only classify known boxed Windows engine editions and matching codes."""
    if not re.fullmatch(r"1[4-7](?:\.[0-9]{1,5}){2,3}", version):
        raise ValueError
    major = int(version[:2])
    match = re.fullmatch(
        r"(Standard Developer|Enterprise Developer|Enterprise Evaluation|Enterprise|"
        r"Standard|Developer|Evaluation|Web|Express)(?: Edition)?"
        r"( with Advanced Services|: Core-based Licensing)?(?: \(64-bit\))?",
        edition,
        re.IGNORECASE | re.ASCII,
    )
    if not match:
        raise ValueError
    label = match[1].lower()
    if match[2]:
        required = "enterprise" if match[2].startswith(":") else "express"
        if label != required:
            raise ValueError
    standard = label in ("standard", "standard developer")
    if (major == 17 and label == "web") or (major < 17 and label.endswith(" developer")):
        raise ValueError
    expected = 4 if label == "express" else 2 if standard or label == "web" else 3
    if registry:
        code = expected
    if type(code) is not int or code != expected:
        raise ValueError
    s3 = _discovery.s3_capability(dict(product_version=version, edition=edition, engine_edition=code))
    gates = {
        "agent": _gate(code != 4, "SQL Server Agent is unavailable on Express"),
        "basic_ag": _gate(standard, "Basic availability groups require Standard"),
        "availability_groups": _gate(code == 3, "Full availability groups require Enterprise"),
        "backup_compression": _gate(standard or code == 3, "Requires Standard or Enterprise"),
        "tde": _gate(code == 3 or (major >= 15 and standard), "Requires Enterprise or Standard 2019+"),
        "s3_backup": _gate(s3["s3_backup_supported"], s3["reason"]),
    }
    return dict(product_version=version, major_version=major, edition=edition,
                features=gates, setup_flags=_setup_flags(major))


def registry_report(instance_name):
    """Use fresh local Setup metadata without probing the SQL connection."""
    if not isinstance(instance_name, str) or not re.fullmatch(r"[A-Za-z0-9_$#]{1,16}", instance_name):
        raise ValueError
    snapshot = _discovery.cached_snapshot(refresh=True)
    if ("status" in snapshot and snapshot["status"] != "installed") or (
        "installed" in snapshot and snapshot["installed"] is not True
    ):
        raise ValueError
    (row,) = [item for item in snapshot["instances"]
              if item["name"].casefold() == instance_name.casefold()]
    return feature_report(row["product_version"], row["edition"], None, registry=True)
