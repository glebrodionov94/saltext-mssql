"""Local-only SQL health observations; no SQL text or object names in events."""
import re

_CHECK_SQL = {
    "ag": """SELECT TOP (1) r.role, r.synchronization_health
             FROM sys.availability_groups g LEFT JOIN sys.dm_hadr_availability_replica_states r
             ON g.group_id=r.group_id AND r.is_local=1 WHERE g.name=?""",
    "endpoint": "SELECT TOP (1) state FROM sys.endpoints WHERE name=?",
    "security": """SELECT TOP (1) CONVERT(int, value_in_use)
                   FROM sys.configurations WHERE name=?""",
    "audit": """SELECT TOP (1) a.is_state_enabled, s.status FROM sys.server_audits a
                LEFT JOIN sys.dm_server_audit_status s ON a.audit_id=s.audit_id WHERE a.name=?""",
    "replication": """SELECT TOP (1) h.current_delivery_latency,
                             h.[time], h.runstatus, GETDATE() AS sampled_at
                      FROM [{db}].dbo.MSdistribution_agents a OUTER APPLY (
                        SELECT TOP (1) current_delivery_latency, [time], runstatus
                        FROM [{db}].dbo.MSdistribution_history WHERE agent_id=a.id
                        ORDER BY [time] DESC, [timestamp] DESC
                      ) h WHERE a.id=?""",
}
CHECKS = frozenset(_CHECK_SQL)
_SECURITY = ("xp_cmdshell", "clr enabled", "Ad Hoc Distributed Queries",
             "Ole Automation Procedures", "cross db ownership chaining")
_ROLES = {0: "resolving", 1: "primary", 2: "secondary"}


def backup_freshness_query(database_name):
    """Filter current names only; msdb history follows the database GUID across renames."""
    clause = " AND d.name = ?" if database_name is not None else ""
    sql = """
        SELECT d.name AS database_name, d.recovery_model_desc AS recovery_model,
               CASE WHEN d.state_desc = 'ONLINE' AND r.database_guid IS NULL
                    THEN 'UNKNOWN' ELSE d.state_desc END AS state,
               h.full_finish, h.log_finish,
               DATEDIFF_BIG(second, h.full_finish, GETDATE()) AS full_age,
               DATEDIFF_BIG(second, h.log_finish, GETDATE()) AS log_age
        FROM sys.databases AS d
        LEFT JOIN sys.database_recovery_status AS r ON r.database_id = d.database_id
        OUTER APPLY (
            SELECT MAX(CASE WHEN b.type = 'D' THEN b.backup_finish_date END) AS full_finish,
                   MAX(CASE WHEN b.type = 'L' THEN b.backup_finish_date END) AS log_finish
            FROM msdb.dbo.backupset AS b
            WHERE b.database_guid = r.database_guid AND b.is_snapshot = 0
              AND b.type IN ('D', 'L') AND b.backup_finish_date IS NOT NULL
              AND b.is_copy_only = 0 AND b.is_damaged = 0
        ) AS h
        WHERE d.database_id > 4 AND d.source_database_id IS NULL
    """ + clause + " ORDER BY d.name"
    return sql, (() if database_name is None else (database_name,))


def defaults(kind):
    options = {"target": None}
    if kind == "replication":
        options.update(distribution_database="distribution", threshold=30000, max_age=300)
    if kind == "security":
        options["expected"] = False
    return options


def validate(kind, opts):
    target = opts["target"]
    if kind == "replication":
        db = opts["distribution_database"]
        age = opts["max_age"]
        if not isinstance(db, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$-]{0,127}", db):
            raise ValueError("Invalid local distribution database")
        if type(target) is not int or not 1 <= target <= 2147483647:
            raise ValueError("Expected positive distribution agent ID")
        if type(age) is not int or not 1 <= age <= 86400:
            raise ValueError("Invalid history age")
    elif kind == "security":
        if target not in _SECURITY or type(opts["expected"]) is not bool:
            raise ValueError("Expected an allowlisted security option and boolean expected")
    elif not isinstance(target, str) or not target.strip() or len(target) > 128 or "\0" in target:
        raise ValueError("Expected a resource name")


# Check capability and metadata visibility before interpreting absence as unconfigured.
_PROBE = """SELECT CASE
    WHEN SERVERPROPERTY('ProductMajorVersion') IS NULL THEN 'unavailable'
    WHEN CONVERT(int, SERVERPROPERTY('ProductMajorVersion')) < 11 THEN 'unsupported'
    {capability}
    WHEN COALESCE(HAS_PERMS_BY_NAME(NULL,NULL,'VIEW ANY DEFINITION'),0)=0 THEN 'unavailable'
    {visibility}
    ELSE 'ready' END"""
# SQL Server 2022 splits state visibility by view, not by beacon name.
_STATE_RIGHTS = {
    "ag": "VIEW SERVER PERFORMANCE STATE",
    "audit": "VIEW SERVER SECURITY STATE",
    "endpoint": "VIEW SERVER SECURITY STATE",
    "security": "VIEW SERVER PERFORMANCE STATE",
}
_MODERN = """WHEN CONVERT(int,SERVERPROPERTY('ProductMajorVersion')) >= 16
    AND COALESCE(HAS_PERMS_BY_NAME(NULL,NULL,'{permission}'),0)=0 THEN 'unavailable'"""
_LEGACY_DMV = """WHEN CONVERT(int,SERVERPROPERTY('ProductMajorVersion')) < 16
    AND COALESCE(HAS_PERMS_BY_NAME(NULL,NULL,'VIEW SERVER STATE'),0)=0 THEN 'unavailable'"""
_EDITION = """WHEN SERVERPROPERTY('EngineEdition') IS NULL
    OR SERVERPROPERTY('Edition') IS NULL THEN 'unavailable'
    WHEN CONVERT(int,SERVERPROPERTY('EngineEdition')) NOT IN (2,3)
    OR CONVERT(nvarchar(128),SERVERPROPERTY('Edition')) LIKE '%Web%' THEN 'unsupported'"""


def read(cursor, kind, opts):
    capability = visibility = ""
    args = ()
    query = _CHECK_SQL[kind]
    if kind == "ag":
        capability = _EDITION + """
          WHEN CONVERT(int,SERVERPROPERTY('ProductMajorVersion')) < 13
          AND SERVERPROPERTY('EngineEdition')=2 THEN 'unsupported'
          WHEN SERVERPROPERTY('IsHadrEnabled') IS NULL THEN 'unavailable'
          WHEN CONVERT(int,SERVERPROPERTY('IsHadrEnabled'))=0 THEN 'unconfigured'
          WHEN CONVERT(int,SERVERPROPERTY('IsHadrEnabled'))<>1 THEN 'unavailable'"""
    if kind in _STATE_RIGHTS:
        visibility = _MODERN.format(permission=_STATE_RIGHTS[kind])
        if kind in ("ag", "audit"):
            visibility += "\n" + _LEGACY_DMV
    elif kind == "replication":
        capability = _EDITION
        visibility = """WHEN COALESCE(HAS_PERMS_BY_NAME(NULL,NULL,'VIEW ANY DATABASE'),0)=0
          THEN 'unavailable'
          WHEN EXISTS (SELECT 1 FROM sys.databases WHERE name=?
                       AND (state <> 0 OR state IS NULL OR is_distributor IS NULL))
          THEN 'unavailable'
          WHEN NOT EXISTS (SELECT 1 FROM sys.databases WHERE name=? AND is_distributor=1)
          THEN 'unconfigured'"""
        args = (opts["distribution_database"],) * 2
        query = query.format(db=args[0])  # Strict simple identifier checked before submission.
    cursor.execute(_PROBE.format(capability=capability, visibility=visibility), *args)
    probe = cursor.fetchone()
    if probe is None or len(probe) != 1:
        return "unavailable"
    status = probe[0]
    if status != "ready":
        return status if status in ("unconfigured", "unsupported") else "unavailable"
    cursor.execute(query, opts["target"])
    row = cursor.fetchone()
    if kind == "replication" and row is not None:
        # DATEDIFF counts boundaries, which can hide stale or future history.
        if len(row) != 4:
            return "unavailable"
        latency, observed, status, sampled = row
        age = None if observed is None or sampled is None else (sampled - observed).total_seconds()
        return latency, age, status
    return tuple(row) if row is not None else "unconfigured"


def _replication_condition(opts, row):
    if not isinstance(row, tuple) or len(row) != 3:
        return "unavailable"
    latency, age, status = row
    if type(status) is not int or type(age) not in (int, float) or not 0 <= age <= opts["max_age"]:
        return "unavailable"
    # A retry or failure can carry the previous latency or no latency at all.
    if status == 5:
        return "retry"
    if status == 6:
        return "failed"
    # Only Succeed, In progress and Idle provide usable latency evidence.
    if status not in (2, 3, 4) or type(latency) is not int or latency < 0:
        return "unavailable"
    return "lag" if latency >= opts["threshold"] else "healthy"


def _ag_role(row):
    if isinstance(row, tuple) and len(row) == 2 and type(row[0]) is int:
        return _ROLES.get(row[0])
    return None


def _condition(kind, opts, row):
    if isinstance(row, str):
        return row if row in ("unconfigured", "unsupported") else "unavailable"
    if kind == "replication":
        return _replication_condition(opts, row)
    if not isinstance(row, tuple):
        return "unavailable"
    if kind == "ag":
        role = _ag_role(row)
        if role == "resolving":  # Confirmed even without synchronization data.
            return "unhealthy"
        if role is None or type(row[1]) is not int or row[1] not in (0, 1, 2):
            return "unavailable"
        return "healthy" if row[1] == 2 else "unhealthy"
    if kind == "audit":
        # is_state_enabled is SQL bit; runtime status is an integer enum.
        if len(row) != 2 or type(row[0]) not in (bool, int) or row[0] not in (0, 1):
            return "unavailable"
        if not row[0]:
            return "disabled"
        if type(row[1]) is not int or row[1] not in (0, 1, 2, 3, 4):
            return "unavailable"
        return "healthy" if row[1] == 1 else "failed"
    if len(row) != 1 or row[0] is None:
        return "unavailable"
    if kind == "endpoint":
        if type(row[0]) is not int or row[0] not in (0, 1, 2):
            return "unavailable"
        return "healthy" if row[0] == 0 else "not_started"
    if type(row[0]) is not int or row[0] not in (0, 1):
        return "unavailable"
    return "healthy" if row[0] == opts["expected"] else "drift"


def events(kind, opts, state, row):
    condition = _condition(kind, opts, row)
    instance = opts["instance_name"]
    result = []

    def emit(status, **data):
        result.append({"tag": f"{opts['tag']}/{instance}/{status}", "status": status,
                       "instance_name": instance, "resource": opts["tag"], "metric": kind,
                       **data})

    role = _ag_role(row) if kind == "ag" else None
    if role is not None:
        previous = state.get("role")
        if previous and previous != role:
            emit("role_changed", previous_role=previous, role=role)
        state["role"] = role
    previous = state.get("condition")
    state["condition"] = condition
    if previous == condition:
        return result
    if condition in ("unavailable", "unsupported", "unconfigured"):
        emit(condition)
    elif condition == "healthy":
        state.pop("incident", None)
        if previous and opts["emit_recovery"]:
            emit("recovery")
    elif state.get("incident") != condition:
        state["incident"] = condition
        data = {}
        if condition == "lag":
            data.update(value=row[0], unit="ms", threshold=opts["threshold"])
        emit("incident", condition=condition, **data)
    return result
