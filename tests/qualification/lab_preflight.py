"""Read-only probes of one local default instance; never a write authorization."""

import json
import re
import socket
import sys
from contextlib import closing

from saltext.mssql.utils import _ha_service, _reporting_provider
from saltext.mssql.utils import _windows_provider, _windows_settings
from saltext.mssql.utils._platform import require_windows

INSTANCE = "MSSQLSERVER"
LANES = ("host", "SSRS", "PBIRS", "wsfc")

# No DSN, SQL text or target from argv, environment, Salt or Pillar.
_CONNECTION = (
    "DRIVER={ODBC Driver 17 for SQL Server};SERVER=lpc:.;DATABASE=master;Trusted_Connection=Yes;"
)
_BASE = """SELECT CAST(SERVERPROPERTY('MachineName') AS nvarchar(128)) AS machine,
    @@SERVICENAME AS instance, CAST(SERVERPROPERTY('IsClustered') AS int) AS fci,
    CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(64)) AS build,
    CAST(SERVERPROPERTY('EngineEdition') AS int) AS engine,
    IS_SRVROLEMEMBER('sysadmin') AS sysadmin,
    CASE WHEN CONNECTIONPROPERTY('net_transport') = N'Shared memory'
         AND CONNECTIONPROPERTY('auth_scheme') IN (N'NTLM', N'KERBEROS')
         THEN 1 ELSE 0 END AS local_auth,
"""
_CATALOG = """    CASE WHEN DB_ID(N'ReportServer') IS NULL
         AND DB_ID(N'ReportServerTempDB') IS NULL THEN 1 ELSE 0 END AS catalog_free"""
_WSFC = """    CAST(SERVERPROPERTY('IsHadrEnabled') AS int) AS active,
    CASE WHEN HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW ANY DEFINITION') = 1
         AND HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW SERVER STATE') = 1 THEN 1 ELSE 0 END AS metadata,
    CASE WHEN CAST(SERVERPROPERTY('Edition') AS nvarchar(128)) NOT LIKE N'%Web Edition%'
         THEN 1 ELSE 0 END AS ag_edition,
    (SELECT COUNT(*) FROM sys.dm_hadr_cluster
        WHERE cluster_name <> N'' AND quorum_state_desc = N'NORMAL_QUORUM') AS quorum,
    (SELECT COUNT(*) FROM sys.database_mirroring_endpoints e
        JOIN sys.tcp_endpoints t ON e.endpoint_id = t.endpoint_id
        WHERE e.state_desc = N'STARTED' AND t.port = 5022 AND e.role_desc = N'ALL'
            AND e.is_encryption_enabled = 1) AS endpoint"""


def probe_sql(lane):
    import pyodbc

    query = _BASE + {"wsfc": _WSFC, "SSRS": _CATALOG, "PBIRS": _CATALOG}[lane]
    with closing(pyodbc.connect(_CONNECTION, timeout=5, autocommit=True)) as conn:
        conn.timeout = 5
        with closing(conn.cursor()) as cursor:
            cursor.execute(query)
            (row,) = cursor.fetchall()
            return dict(zip((item[0] for item in cursor.description), row, strict=True))


def host_checks(facts, engine, cert):
    facts["stage"] = "account_wmi"
    account = _windows_provider.run("account", engine)
    identity = account["state"]["account"]
    if account["state"]["service"] != INSTANCE or not identity:
        raise ValueError
    facts["identity_configured"] = True
    if account["admin"] is not True:
        return {"admin": False}
    facts["stage"] = "tls"
    options = _windows_settings.tls(cert, True, [], False, "present", False) if cert else {}
    snapshot = _windows_provider.run("tls", {**engine, **options})
    tls = snapshot["state"]
    facts.update(bound=bool(tls["thumbprint"]), forced=tls["force_encryption"] is True)
    return {
        "admin": snapshot["admin"],
        "same_identity": identity == tls["account"],
        "same_binding": account["state"]["certificate"].lower() == tls["thumbprint"],
        "strict_off": tls["strict"] is False,
        "certificate_selected": cert is not None,
        "key_read": cert is not None and tls["key_read"],
    }


def reporting_checks(facts, sql):
    product = facts["lane"]
    facts["stage"] = "inventory"
    inventory = _reporting_provider.run(product, "inventory")
    if type(inventory["installed"]) is not bool:
        raise ValueError
    facts["installed"] = inventory["installed"]
    checks = {
        "admin": inventory["admin"],
        "installed": inventory["installed"],
        "sysadmin": sql["sysadmin"] == 1,
        "catalog_free": sql["sysadmin"] == 1 and sql["catalog_free"] == 1,
    }
    if not inventory["installed"]:
        return checks
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", inventory["version"]):
        raise ValueError
    facts["product_version"] = inventory["version"]
    facts["stage"] = "report_wmi"
    state = _reporting_provider.run(product, "read")["state"]
    checks.update(
        identity=bool(state["identity"]),
        unbound=(
            state["initialized"] is False
            and state["database"] == ""
            and state["database_server"] == ""
        ),
    )
    return checks


def collect(facts, host, cert):
    facts["stage"] = "discovery"
    require_windows()
    engine = _windows_settings.engine(INSTANCE)
    if engine["instance"] != INSTANCE or engine["service"] != INSTANCE:
        raise ValueError
    lane = facts["lane"]
    if lane == "host":
        return host_checks(facts, engine, cert)
    facts["stage"] = "sql"
    sql = probe_sql(lane)
    if (
        sql["machine"].casefold() != host.casefold()
        or sql["instance"] != INSTANCE
        or sql["local_auth"] != 1
        or sql["fci"] != 0
        or not re.fullmatch(r"(?:14|15|16|17)\.[0-9]+\.[0-9]+\.[0-9]+", sql["build"])
        or sql["engine"] not in (2, 3)
    ):
        raise ValueError
    facts.update(build=sql["build"], engine_edition=sql["engine"])
    if lane != "wsfc":
        return reporting_checks(facts, sql)
    if sql["active"] not in (0, 1):
        raise ValueError
    facts["stage"] = "hadr_wmi"
    state = _ha_service.setting(INSTANCE)
    checks = {key: state[key] for key in ("cluster", "configured")}
    if type(state["configured"]) is not bool:
        raise ValueError
    facts["restart_pending"] = state["configured"] != bool(sql["active"])
    for key in ("active", "metadata", "ag_edition", "quorum", "endpoint"):
        checks[key] = sql[key] == 1
    return checks


def preflight(argv):
    """Require literal consent and explicit local target before any provider call."""
    if (
        len(argv) not in (4, 5)
        or argv[0] != "--read-only"
        or not argv[1]
        or argv[1].casefold() != socket.gethostname().casefold()
        or argv[2] != INSTANCE
        or argv[3] not in LANES
        or (len(argv) == 5 and (argv[3] != "host" or not re.fullmatch("[0-9a-fA-F]{40}", argv[4])))
    ):
        return 2, {"status": "refused"}
    facts = {"lane": argv[3]}
    try:
        checks = collect(facts, argv[1], argv[4] if len(argv) == 5 else None)
        missing = [key for key, value in checks.items() if value is not True]
        if not checks:
            raise ValueError
    except Exception:
        # Never pass through provider errors, revisions, names or raw SQL rows.
        return 4, {"status": "unavailable", **facts}
    if missing:
        return 3, {"status": "blocked", "missing": missing, **facts}
    return 0, {"status": "observed", **facts}


if __name__ == "__main__":
    code, report = preflight(sys.argv[1:])
    print(json.dumps(report, sort_keys=True))
    sys.exit(code)
