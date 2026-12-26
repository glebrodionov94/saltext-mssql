"""Local SQL Server logins, database users, roles, and memberships."""
from __future__ import annotations
import logging
from saltext.mssql.utils._connection import connect
from saltext.mssql.utils._sql import execute_query, quote_identifier
from saltext.mssql.utils._platform import is_windows

log = logging.getLogger(__name__)
__virtualname__ = "win_mssql_security"

def __virtual__():
    if not is_windows():
        return False, "win_mssql_security is supported only on Windows Minions"
    return __virtualname__

def _query(sql, params=(), instance_name="MSSQLSERVER", database="master"):
    conn = connect(instance_name, __pillar__, 5, database)
    try:
        return execute_query(conn, sql, params)
    finally:
        conn.close()

def _run(sql, instance_name="MSSQLSERVER", confirm=False):
    if confirm is not True:
        return {"result": False, "error": "A modifying security operation requires confirm=True"}
    conn = connect(instance_name, __pillar__, 15, "master")
    try:
        cursor = conn.cursor()
        try:
            cursor.execute(sql)
            return {"result": True, "rowcount": int(cursor.rowcount)}
        finally:
            cursor.close()
    finally:
        conn.close()

def login_list(instance_name="MSSQLSERVER"):
    """List server principals without returning password material."""
    try:
        rows = _query("""
            SELECT sp.name, sp.type_desc AS login_type, sp.is_disabled,
                   sp.default_database_name, sp.create_date, sp.modify_date
            FROM sys.server_principals AS sp
            WHERE sp.type IN ('S', 'U', 'G') AND sp.name NOT LIKE '##%'
            ORDER BY sp.name
        """, instance_name=instance_name)["rows"]
        return {"result": True, "logins": rows}
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def login_info(name, instance_name="MSSQLSERVER"):
    """Return one login's metadata, never its secret."""
    try:
        rows = _query("""
            SELECT sp.name, sp.type_desc AS login_type, sp.is_disabled,
                   sp.default_database_name, sp.create_date, sp.modify_date,
                   sl.is_policy_checked, sl.is_expiration_checked
            FROM sys.server_principals AS sp
            LEFT JOIN sys.sql_logins AS sl ON sp.principal_id = sl.principal_id
            WHERE sp.name = ?
        """, (name,), instance_name)["rows"]
        return {"result": True, "exists": bool(rows), "login": rows[0] if rows else None}
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def create_login(name, login_type="windows", password_profile=None, instance_name="MSSQLSERVER",
                 default_database="master", check_policy=True, check_expiration=False, confirm=False):
    """Create a Windows or SQL login. SQL passwords are read only from Pillar."""
    if confirm is not True:
        return {"result": False, "error": "Creating a login requires confirm=True"}
    try:
        login_id = quote_identifier(name)
        login_type = str(login_type).lower()
        if login_type == "windows":
            sql = f"CREATE LOGIN {login_id} FROM WINDOWS WITH DEFAULT_DATABASE = {quote_identifier(default_database)}"
        elif login_type == "sql":
            if check_expiration and not check_policy:
                raise ValueError("check_expiration=True requires check_policy=True")
            profile = password_profile or name
            password = (
                __pillar__.get("win_mssql", {})
                .get("security", {})
                .get("sql_logins", {})
                .get(profile, {})
                .get("password")
            )
            if not password:
                raise ValueError(f"No SQL login password found in Pillar profile {profile!r}")
            escaped = str(password).replace("'", "''")
            policy = "ON" if check_policy else "OFF"
            expiration = "ON" if check_expiration else "OFF"
            sql = (
                f"CREATE LOGIN {login_id} WITH PASSWORD = N'{escaped}', "
                f"CHECK_POLICY = {policy}, CHECK_EXPIRATION = {expiration}, "
                f"DEFAULT_DATABASE = {quote_identifier(default_database)}"
            )
        else:
            raise ValueError("login_type must be 'windows' or 'sql'")
        result = _run(sql, instance_name, confirm=True)
        return {"result": True, "name": name, "login_type": login_type, **result}
    except Exception as exc:
        log.warning("Unable to create SQL Server login %s: %s", name, exc)
        return {"result": False, "error": str(exc)}

def set_login_enabled(name, enabled=True, instance_name="MSSQLSERVER", confirm=False):
    """Enable or disable an existing SQL Server login."""
    if confirm is not True:
        return {"result": False, "error": "Changing login state requires confirm=True"}
    try:
        action = "ENABLE" if enabled else "DISABLE"
        result = _run(f"ALTER LOGIN {quote_identifier(name)} {action}", instance_name, confirm=True)
        return {"result": True, "name": name, "enabled": bool(enabled), **result}
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def drop_login(name, instance_name="MSSQLSERVER", confirm=False):
    """Drop a SQL Server login with explicit confirmation."""
    if confirm is not True:
        return {"result": False, "error": "Dropping a login requires confirm=True"}
    try:
        result = _run(f"DROP LOGIN {quote_identifier(name)}", instance_name, confirm=True)
        return {"result": True, "name": name, **result}
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def database_users(database, instance_name="MSSQLSERVER"):
    """List users in one local database."""
    try:
        rows = _query("""
            SELECT dp.name, dp.type_desc AS user_type, dp.default_schema_name,
                   sp.name AS login_name, dp.create_date, dp.modify_date
            FROM sys.database_principals AS dp
            LEFT JOIN sys.server_principals AS sp ON dp.sid = sp.sid
            WHERE dp.type IN ('S', 'U', 'G', 'E', 'X') AND dp.name NOT IN ('dbo','guest','sys','INFORMATION_SCHEMA')
            ORDER BY dp.name
        """, instance_name=instance_name, database=database)["rows"]
        return {"result": True, "database": database, "users": rows}
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def database_user_info(name, database, instance_name="MSSQLSERVER"):
    """Return one database user's metadata."""
    try:
        rows = _query("""
            SELECT dp.name, dp.type_desc AS user_type, dp.default_schema_name,
                   sp.name AS login_name
            FROM sys.database_principals AS dp
            LEFT JOIN sys.server_principals AS sp ON dp.sid = sp.sid
            WHERE dp.name = ?
        """, (name,), instance_name, database)["rows"]
        return {"result": True, "exists": bool(rows), "user": rows[0] if rows else None}
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def create_database_user(name, database, login_name=None, default_schema=None,
                         instance_name="MSSQLSERVER", confirm=False):
    """Create a database user mapped to a login or WITHOUT LOGIN."""
    if confirm is not True:
        return {"result": False, "error": "Creating a database user requires confirm=True"}
    try:
        sql = f"CREATE USER {quote_identifier(name)}"
        if login_name:
            sql += f" FOR LOGIN {quote_identifier(login_name)}"
        else:
            sql += " WITHOUT LOGIN"
        if default_schema:
            sql += f" WITH DEFAULT_SCHEMA = {quote_identifier(default_schema)}"
        conn = connect(instance_name, __pillar__, 15, database)
        try:
            cursor = conn.cursor()
            try:
                cursor.execute(sql)
                return {"result": True, "database": database, "name": name}
            finally:
                cursor.close()
        finally:
            conn.close()
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def drop_database_user(name, database, instance_name="MSSQLSERVER", confirm=False):
    """Drop a database user with explicit confirmation."""
    if confirm is not True:
        return {"result": False, "error": "Dropping a database user requires confirm=True"}
    try:
        conn = connect(instance_name, __pillar__, 15, database)
        try:
            cursor = conn.cursor()
            try:
                cursor.execute(f"DROP USER {quote_identifier(name)}")
                return {"result": True, "database": database, "name": name}
            finally:
                cursor.close()
        finally:
            conn.close()
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def database_role_membership(role, member, database, instance_name="MSSQLSERVER"):
    """Check whether a database user belongs to a database role."""
    try:
        rows = _query("""
            SELECT 1 AS is_member
            FROM sys.database_role_members AS drm
            JOIN sys.database_principals AS r ON drm.role_principal_id = r.principal_id
            JOIN sys.database_principals AS m ON drm.member_principal_id = m.principal_id
            WHERE r.name = ? AND m.name = ?
        """, (role, member), instance_name, database)["rows"]
        return {"result": True, "is_member": bool(rows), "role": role, "member": member, "database": database}
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def set_database_role_member(role, member, database, add=True, instance_name="MSSQLSERVER", confirm=False):
    """Add or remove a database user from a database role."""
    if confirm is not True:
        return {"result": False, "error": "Changing role membership requires confirm=True"}
    try:
        action = "ADD" if add else "DROP"
        sql = f"ALTER ROLE {quote_identifier(role)} {action} MEMBER {quote_identifier(member)}"
        conn = connect(instance_name, __pillar__, 15, database)
        try:
            cursor = conn.cursor()
            try:
                cursor.execute(sql)
                return {"result": True, "database": database, "role": role, "member": member, "added": bool(add)}
            finally:
                cursor.close()
        finally:
            conn.close()
    except Exception as exc:
        return {"result": False, "error": str(exc)}


def server_role_list(instance_name="MSSQLSERVER"):
    """List fixed and user-defined server roles."""
    try:
        rows = _query("""
            SELECT name, is_fixed_role, create_date, modify_date
            FROM sys.server_principals WHERE type = 'R' ORDER BY name
        """, instance_name=instance_name)["rows"]
        return {"result": True, "roles": rows}
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def server_role_membership(role, member, instance_name="MSSQLSERVER"):
    """Check server-role membership."""
    try:
        rows = _query("""
            SELECT 1 AS is_member
            FROM sys.server_role_members AS rm
            JOIN sys.server_principals AS r ON rm.role_principal_id = r.principal_id
            JOIN sys.server_principals AS m ON rm.member_principal_id = m.principal_id
            WHERE r.name = ? AND m.name = ?
        """, (role, member), instance_name)["rows"]
        return {"result": True, "is_member": bool(rows), "role": role, "member": member}
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def set_server_role_member(role, member, add=True, instance_name="MSSQLSERVER", confirm=False):
    """Add or remove a login from a server role."""
    if confirm is not True:
        return {"result": False, "error": "Changing server-role membership requires confirm=True"}
    try:
        action = "ADD" if add else "DROP"
        sql = f"ALTER SERVER ROLE {quote_identifier(role)} {action} MEMBER {quote_identifier(member)}"
        result = _run(sql, instance_name, confirm=True)
        return {"result": True, "role": role, "member": member, "added": bool(add), **result}
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def database_role_list(database, instance_name="MSSQLSERVER"):
    """List database roles in a local database."""
    try:
        rows = _query("""
            SELECT name, type_desc, is_fixed_role, create_date, modify_date
            FROM sys.database_principals
            WHERE type = 'R' ORDER BY name
        """, instance_name=instance_name, database=database)["rows"]
        return {"result": True, "database": database, "roles": rows}
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def create_database_role(name, database, owner=None, instance_name="MSSQLSERVER", confirm=False):
    """Create a user-defined database role."""
    if confirm is not True:
        return {"result": False, "error": "Creating a database role requires confirm=True"}
    try:
        sql = f"CREATE ROLE {quote_identifier(name)}"
        if owner:
            sql += f" AUTHORIZATION {quote_identifier(owner)}"
        conn = connect(instance_name, __pillar__, 15, database)
        try:
            cursor = conn.cursor()
            try:
                cursor.execute(sql)
                return {"result": True, "database": database, "role": name}
            finally:
                cursor.close()
        finally:
            conn.close()
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def drop_database_role(name, database, instance_name="MSSQLSERVER", confirm=False):
    """Drop a database role with explicit confirmation."""
    if confirm is not True:
        return {"result": False, "error": "Dropping a database role requires confirm=True"}
    try:
        conn = connect(instance_name, __pillar__, 15, database)
        try:
            cursor = conn.cursor()
            try:
                cursor.execute(f"DROP ROLE {quote_identifier(name)}")
                return {"result": True, "database": database, "role": name}
            finally:
                cursor.close()
        finally:
            conn.close()
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def map_database_user(name, login_name, database, instance_name="MSSQLSERVER", confirm=False):
    """Remap an existing database user to a server login."""
    if confirm is not True:
        return {"result": False, "error": "Remapping a database user requires confirm=True"}
    try:
        sql = f"ALTER USER {quote_identifier(name)} WITH LOGIN = {quote_identifier(login_name)}"
        conn = connect(instance_name, __pillar__, 15, database)
        try:
            cursor = conn.cursor()
            try:
                cursor.execute(sql)
                return {"result": True, "database": database, "user": name, "login": login_name}
            finally:
                cursor.close()
        finally:
            conn.close()
    except Exception as exc:
        return {"result": False, "error": str(exc)}


def create_server_role(name, owner=None, instance_name="MSSQLSERVER", confirm=False):
    """Create a user-defined server role."""
    if confirm is not True:
        return {"result": False, "error": "Creating a server role requires confirm=True"}
    try:
        sql = f"CREATE SERVER ROLE {quote_identifier(name)}"
        if owner:
            sql += f" AUTHORIZATION {quote_identifier(owner)}"
        result = _run(sql, instance_name, confirm=True)
        return {"result": True, "role": name, **result}
    except Exception as exc:
        return {"result": False, "error": str(exc)}

def drop_server_role(name, instance_name="MSSQLSERVER", confirm=False):
    """Drop a user-defined server role with explicit confirmation."""
    if confirm is not True:
        return {"result": False, "error": "Dropping a server role requires confirm=True"}
    try:
        result = _run(f"DROP SERVER ROLE {quote_identifier(name)}", instance_name, confirm=True)
        return {"result": True, "role": name, **result}
    except Exception as exc:
        return {"result": False, "error": str(exc)}
