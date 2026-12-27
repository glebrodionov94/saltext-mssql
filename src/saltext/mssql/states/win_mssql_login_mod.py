"""Idempotent states for SQL Server logins."""
from __future__ import annotations

from saltext.mssql.utils import _security

__virtualname__ = "win_mssql_login"


def __virtual__():
    if "win_mssql_security.manage_principal" not in __salt__:
        return False, "The win_mssql_security execution module is not available"
    return __virtualname__


def present(name, login_type=None, password_profile=None, instance_name="MSSQLSERVER",
            default_database=None, check_policy=None, check_expiration=None):
    """Manage explicit fields only. Preview shows drift; repeats leave passwords alone.

    .. code-block:: yaml

        app:
          win_mssql_login.present:
            - login_type: sql
            - password_profile: app
            - default_database: Lab
    """
    return _security.state(__salt__, __opts__, name, "login", instance_name,
                           login_type=login_type, password_profile=password_profile,
                           default_database=default_database, check_policy=check_policy,
                           check_expiration=check_expiration)


def absent(name, instance_name="MSSQLSERVER", allow_drop=False):
    """Preview a guarded drop. Missing principals are a no-op.

    .. code-block:: yaml

        retired:
          win_mssql_login.absent:
            - allow_drop: true
    """
    return _security.state(__salt__, __opts__, name, "login", instance_name,
                           absent=True, allow_drop=allow_drop)


def enabled(name, instance_name="MSSQLSERVER"):
    """Preview the login status change; matching status is a no-op.

    .. code-block:: yaml

        app:
          win_mssql_login.enabled: []
    """
    return _security.state(__salt__, __opts__, name, "login", instance_name, enabled=True)


def disabled(name, instance_name="MSSQLSERVER"):
    """Preview the login status change; matching status is a no-op.

    .. code-block:: yaml

        app:
          win_mssql_login.disabled: []
    """
    return _security.state(__salt__, __opts__, name, "login", instance_name, enabled=False)
