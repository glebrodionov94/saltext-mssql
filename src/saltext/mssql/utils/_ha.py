"""Common checks and change reporting for local SQL Server HA resources."""

from dataclasses import dataclass
from dataclasses import field

from saltext.mssql.utils._sql import execute_query
from saltext.mssql.utils._sql import quote_identifier


class Refusal(ValueError):
    """Only controlled messages from HA checks may reach Salt."""


class AccessDenied(PermissionError):
    """Controlled permission diagnostic."""


class Unavailable(RuntimeError):
    """Controlled runtime diagnostic."""


class Pending(Refusal):
    """WSFC or endpoint metadata has not converged yet."""


def message(exc):
    if isinstance(exc, (Refusal, AccessDenied, Unavailable)):
        return str(exc)
    return "Local HA operation failed. Inspect configuration before retrying"


def identifier(value, label="name"):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise Refusal(f"{label} must be a nonempty identifier without surrounding whitespace")
    if len(value.encode("utf-16-le")) > 256:
        raise Refusal(f"{label} exceeds 128 UTF-16 code units")
    return quote_identifier(value)


def literal(value):
    """Quote already validated replica names and URLs in DDL that cannot bind variables."""
    return "N'" + value.replace("'", "''") + "'"


def number(value, label, low=1, high=65535):
    if type(value) is not int or not low <= value <= high:
        raise Refusal(f"{label} must be an integer from {low} to {high}")
    return value


def choice(value, options, label):
    if not isinstance(value, str) or value.upper() not in options:
        raise Refusal(f"Invalid {label}. Expected one of {', '.join(options)}")
    return value.upper()


def rows(conn, sql, *params, required=()):
    result = execute_query(conn, sql, params)
    columns = result.get("columns")
    if (not columns or len({key.casefold() for key in columns}) != len(columns)
            or not set(required).issubset(columns)
            or any(set(row) != set(columns) for row in result["rows"])):
        raise Refusal("Incomplete HA result set")
    if required:
        return [{key: row[key] for key in required} for row in result["rows"]]
    return result["rows"]


def one(conn, sql, *params, required=()):
    data = rows(conn, sql, *params, required=required)
    if len(data) > 1:
        raise Unavailable("Ambiguous SQL Server HA resource")
    return data[0] if data else None


def capability_row(conn, *, readiness=False):
    extra = ""
    if readiness:
        extra = """, HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW SERVER PERFORMANCE STATE')
                      AS performance_state"""
    return one(
        conn,
        f"""SELECT CAST(SERVERPROPERTY('ProductMajorVersion') AS int) AS major,
                  CAST(SERVERPROPERTY('EngineEdition') AS int) AS engine,
                  CAST(SERVERPROPERTY('Edition') AS nvarchar(128)) AS edition,
                  CAST(SERVERPROPERTY('ServerName') AS nvarchar(256)) AS server_name,
                  ISNULL(CAST(SERVERPROPERTY('InstanceName') AS nvarchar(128)),
                         N'MSSQLSERVER') AS instance_name,
                  CAST(SERVERPROPERTY('IsHadrEnabled') AS int) AS hadr,
                  CAST(SERVERPROPERTY('IsClustered') AS int) AS fci,
                  IS_SRVROLEMEMBER('sysadmin') AS is_admin,
                  HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW ANY DEFINITION') AS metadata,
                  HAS_PERMS_BY_NAME(NULL, NULL, 'VIEW SERVER STATE') AS server_state,
                  HAS_PERMS_BY_NAME(NULL, NULL, 'CREATE ENDPOINT') AS create_endpoint,
                  HAS_PERMS_BY_NAME(NULL, NULL, 'ALTER ANY ENDPOINT') AS alter_endpoint,
                  HAS_PERMS_BY_NAME(NULL, NULL, 'ALTER ANY AVAILABILITY GROUP') AS alter_ag,
                  HAS_PERMS_BY_NAME(NULL, NULL, 'ALTER ANY DATABASE') AS alter_db{extra}""",
    )


def check_platform(caps, resource):
    if not caps or (caps["major"] or 0) < 11 or caps["engine"] not in (2, 3, 4):
        raise Refusal("Requires local SQL Server 2012 or later")
    if caps["metadata"] != 1 or caps["server_state"] != 1:
        raise AccessDenied("Requires VIEW ANY DEFINITION and VIEW SERVER STATE")
    if resource == "endpoint":
        return
    edition = caps["edition"] or ""
    if caps["engine"] not in (2, 3) or "Web Edition" in edition:
        raise Refusal("Always On requires an edition supporting availability groups")
    if caps["engine"] == 2 and caps["major"] < 13:
        raise Refusal("Basic availability groups require SQL Server 2016 or later")


def capabilities(conn, resource):
    caps = capability_row(conn)
    check_platform(caps, resource)
    if resource == "endpoint":
        return caps
    if caps["hadr"] not in (0, 1):
        raise Unavailable("Cannot determine IsHadrEnabled")
    if resource != "always_on" and not caps["hadr"]:
        raise Unavailable("Always On is not active. Check configuration and pending restart")
    return caps


def authorize(conn, caps, resource, action):
    if resource == "endpoint":
        key = "create_endpoint" if action == "create" else "alter_endpoint"
        if not caps["is_admin"] and caps[key] != 1:
            raise AccessDenied(f"Missing {key} permission on the local instance")
        return
    if not caps["is_admin"]:
        if resource == "group" and action == "create":
            raise AccessDenied("Creating an availability group requires sysadmin")
        if caps["alter_ag"] != 1 or caps["alter_db"] != 1:
            raise AccessDenied("Requires ALTER ANY AVAILABILITY GROUP and ALTER ANY DATABASE")
    cluster = one(conn, "SELECT cluster_name FROM sys.dm_hadr_cluster WHERE cluster_name <> N''",
                  required=("cluster_name",))
    if not cluster or not cluster["cluster_name"]:
        raise Unavailable("A local WSFC cluster with quorum is required")


@dataclass
class Plan:
    """A read snapshot plus the exact, ordered DDL needed to converge."""

    current: dict | None
    changes: dict = field(default_factory=dict)
    statements: list = field(default_factory=list)
    action: str = "alter"
    parent: dict | None = None
    local: dict | None = None
    cluster: dict | None = None

    def change(self, key, old, new, sql=None):
        if old != new:
            self.changes[key] = {"old": old, "new": new}
            if sql:
                self.statements.append(sql)

    def create(self, fields, sql):
        self.action = "create"
        self.change("resource", None, fields, sql)

    def remove(self, sql):
        self.action = "drop"
        self.change("resource", self.current, None, sql)
