"""Read session counts without retrieving request text."""

from contextlib import closing

from saltext.mssql.utils import _connection

# Preserve the permission result even when no other session matches. Group
# requests by session so multiple active result sets never inflate counts.
_SQL = """
SELECT p.allowed, s.session_id, DB_NAME(s.database_id), s.login_name,
       s.program_name, s.host_name,
       MAX(CASE WHEN r.session_id IS NOT NULL THEN 1 ELSE 0 END),
       CASE WHEN s.status = 'sleeping' THEN 1 ELSE 0 END,
       MAX(CASE WHEN r.blocking_session_id <> 0 THEN 1 ELSE 0 END)
FROM (VALUES (HAS_PERMS_BY_NAME(NULL, NULL, CASE WHEN
    CONVERT(int, SERVERPROPERTY('ProductMajorVersion')) >= 16
    THEN 'VIEW SERVER PERFORMANCE STATE' ELSE 'VIEW SERVER STATE' END))) AS p(allowed)
LEFT JOIN sys.dm_exec_sessions AS s ON p.allowed = 1 AND s.session_id <> @@SPID
    AND (s.is_user_process = 1 OR ? = 1)
LEFT JOIN sys.dm_exec_requests AS r ON r.session_id = s.session_id
GROUP BY p.allowed, s.session_id, s.database_id, s.login_name,
         s.program_name, s.host_name, s.status
ORDER BY s.session_id
"""


def _counts():
    return dict(total=0, active=0, sleeping=0, blocked=0)


def _aggregate(cursor, instance_name):
    totals = _counts()
    groups = {key: {} for key in ("database", "login", "program", "host")}
    seen = False
    for allowed, sid, db, login, program, host, active, sleeping, blocked in cursor:
        seen = True
        if allowed != 1:
            return dict(
                result=False,
                error="Requires VIEW SERVER STATE or VIEW SERVER PERFORMANCE STATE (2022+)",
            )
        if sid is None:
            continue  # Permission row for a successful empty sample.
        buckets = [totals]
        for key, name in zip(groups, (db, login, program, host)):
            buckets.append(groups[key].setdefault(name, {key: name, **_counts()}))
        for counts in buckets:
            counts["total"] += 1
            counts["active"] += active
            counts["sleeping"] += sleeping
            counts["blocked"] += blocked
    if not seen:
        raise ValueError("Missing session visibility result")
    return dict(
        result=True,
        instance_name=instance_name,
        totals=totals,
        **{f"by_{key}": list(items.values()) for key, items in groups.items()},
    )


def summary(pillar, instance_name, include_system):
    """Return overall and per-dimension session counts for a local instance."""
    if not isinstance(include_system, bool):
        return dict(result=False, error="include_system must be a boolean")
    try:
        with closing(_connection.connect(instance_name=instance_name, pillar=pillar)) as conn:
            conn.timeout = 15
            with closing(conn.cursor()) as cursor:
                cursor.execute(_SQL, int(include_system))
                return _aggregate(cursor, instance_name)
    except Exception:
        return dict(result=False, error="SQL Server session summary unavailable")
